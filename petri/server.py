"""FastAPI app — REST + Server-Sent Events on top of the engine.

Single Python command runs both backend and SPA frontend:

    python -m petri                            # 127.0.0.1:8000
    python -m petri --port 9000 --scenario wash_heavy

Layout persistence: when the user edits node positions in the UI, the
positions for that scenario are saved to a hidden file
`./.petri-layout/{scenario}.jsonl` and loaded automatically next time.
"""
from __future__ import annotations

import asyncio
import json
import logging
import traceback
import uuid
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Mapping, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from .engine import InstanceState, PetriEngine, TransitionInstance
from .net import Phase, Transition
from .scenarios import dump_scenario, list_scenarios, load_scenario, override_source_parts
from .scheduler import FirstAvailable, RandomChoice, RoundRobin, Scheduler
from .tokens import Token
from device.base import (
    Command, CommandHandle, CommandStatus, DeviceError, DeviceRegistry, provision,
)


logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
LAYOUT_DIR = Path(".petri-layout")


SCHEDULERS: Dict[str, type[Scheduler]] = {
    "first": FirstAvailable,
    "random": RandomChoice,
    "round_robin": RoundRobin,
}


def _resolve_binding(
    engine: PetriEngine, t: Transition, token_ids: Optional[List[str]] = None,
) -> tuple[List[Token], dict]:
    """Resolve transition *t*'s first (or matching) enabled binding.

    Returns ``(consumed, binding)`` the same way ``engine.fire`` would
    pick them internally.  Exists so the phase driver can inspect the
    binding *before* the engine consumes the tokens.
    """
    bindings = engine.enabled_bindings(t)
    if not bindings:
        raise RuntimeError(f"transition '{t.id}' is not enabled")
    consumed, binding = bindings[0]
    if token_ids is not None:
        wanted = list(token_ids)
        for cands, b in bindings:
            if [tok.id for tok in cands] == wanted:
                consumed, binding = cands, b
                break
    return consumed, binding


# --------------------------------------------------------------------------- #
# PhaseDriver — pluggable transition execution backend                        #
# --------------------------------------------------------------------------- #

class PhaseDriver(ABC):
    """Pluggable backend for a Session — resolves phases and executes them.

    Participates in the fire/tick lifecycle:

        resolve_phases(t, consumed, binding) → phases  phases for this fire
        after_fire(inst)                       post-fire notification
        before_tick(engine)                    advance current phase work
        enrich_snapshot(snapshot) → snapshot   add backend-specific state

    `binding` is the engine's own variable binding for this fire, passed in
    rather than re-derived so a driver cannot disagree with the engine about
    what a variable is bound to.

    `source_name` identifies the entity consulted to resolve phases at fire
    time; the UI shows it alongside the phase count (e.g. "yaml" vs
    "executor")."""

    source_name = "default"

    @abstractmethod
    def resolve_phases(
        self, t: Transition, consumed: List[Token], binding: Mapping[str, Token]
    ) -> List[Phase]:
        ...

    def after_fire(self, inst: TransitionInstance) -> None:
        pass

    def before_tick(self, engine: PetriEngine) -> None:
        pass

    def reset(self) -> None:
        """Reset backend state so a subsequent simulation starts clean."""
        pass

    def log_state(self, engine: PetriEngine) -> None:
        """Emit a human-readable status line (e.g. world state)."""
        pass

    def enrich_snapshot(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        return snapshot


# --------------------------------------------------------------------------- #
# TEMPORARY SHIM — remove when engine-only provisions a mock device registry   #
# --------------------------------------------------------------------------- #
# Engine-only mode has no device registry, hence no DeviceMonitor. A command
# phase does not tick down and nothing completes it, so a scenario that
# declares its commands hangs on its first phase — silently, no error.
#
# Until engine-only builds a registry of mock devices from `net.devices` (at
# which point every mode drives commands through the same DeviceMonitor and
# this shim is deleted outright), drop the command and let the phase elapse
# as a plain timed wait.
#
# REMOVE WITH: engine-only mock device registry.
# grep: ENGINE_ONLY_COMMAND_SHIM
_ENGINE_ONLY_COMMAND_SHIM_WARNED = False


def _engine_only_command_shim(phase: Phase) -> Phase:
    """ENGINE_ONLY_COMMAND_SHIM — strip a command so the phase can elapse."""
    global _ENGINE_ONLY_COMMAND_SHIM_WARNED
    if phase.command is None:
        return phase
    if not _ENGINE_ONLY_COMMAND_SHIM_WARNED:
        _ENGINE_ONLY_COMMAND_SHIM_WARNED = True
        logger.warning(
            "ENGINE_ONLY_COMMAND_SHIM: no device registry, so declared "
            "command phases (e.g. %s) run as timed waits — nothing is "
            "dispatched. Use --resolver executor for real device execution.",
            phase.name,
        )
    return replace(phase, command=None)


class DefaultPhaseDriver(PhaseDriver):
    """Engine-only mode — phases come from the YAML, no extra execution."""

    source_name = "yaml"

    def resolve_phases(
        self, t: Transition, consumed: List[Token], binding: Mapping[str, Token]
    ) -> List[Phase]:
        # Bind so a declared `$var` device resolves in engine-only mode too,
        # rather than reaching the registry as a literal "$gripper".
        return [
            _engine_only_command_shim(p.bind(binding)) for p in t.static_phases
        ]


class DeviceMonitor:
    """Issues and awaits device commands for command-backed phases.

    For every running instance whose current phase carries a `Phase.command`,
    issues the command through the device registry and spawns a watcher that
    completes (or fails) the phase when the command terminates. Live command
    progress is surfaced to the snapshot.

    `dispatch()` must be called with `session._lock` held whenever the engine
    state may have started a new command phase (after a fire, after a pump
    tick that fired via the scheduler, after a phase completion, after reset).
    """

    def __init__(self, session: "Session", registry: DeviceRegistry) -> None:
        self.session = session
        self.registry = registry
        self._in_flight: Dict[str, "CommandHandle"] = {}
        self._tasks: set[asyncio.Task] = set()

    def dispatch(self) -> None:
        engine = self.session.engine
        for inst in engine.instances.values():
            if inst.id in self._in_flight:
                continue
            if inst.state is not InstanceState.RUNNING:
                continue
            if inst.phase_index >= len(inst.phases):
                continue
            phase = inst.phases[inst.phase_index]
            if phase.command is None:
                continue
            try:
                device = self.registry.get(phase.command.device_id)
                handle = device.issue(Command(phase.command.name, phase.command.args))
            except DeviceError as e:
                engine.fail(inst.id, str(e))
                continue
            self._in_flight[inst.id] = handle
            task = asyncio.create_task(self._watch(inst.id, handle))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _watch(self, instance_id: str, handle: "CommandHandle") -> None:
        result = await handle.wait()
        async with self.session._lock:
            self._in_flight.pop(instance_id, None)
            inst = self.session.engine.instances.get(instance_id)
            if inst is None or inst.state is not InstanceState.RUNNING:
                return
            if result.status is CommandStatus.SUCCEEDED:
                self.session.engine.complete_phase(instance_id)
            else:
                self.session.engine.fail(
                    instance_id, result.message or "command failed"
                )
            self.dispatch()
            self.session._publish()

    def progress(self, instance_id: str) -> Optional[float]:
        handle = self._in_flight.get(instance_id)
        return handle.progress() if handle is not None else None

    def cancel_all(self) -> None:
        for handle in self._in_flight.values():
            handle.cancel()
        self._in_flight.clear()
        for task in list(self._tasks):
            task.cancel()


# --------------------------------------------------------------------------- #
# Layout persistence (append-only JSONL log)                                  #
#                                                                             #
# Every drag appends one JSON line per moved node.  load_layout replays the   #
# log from the YAML positions, so the last write for a given node wins.       #
# This gives free undo: drop the last N lines and replay.                     #
# --------------------------------------------------------------------------- #

def _layout_path(scenario_id: str) -> Path:
    return LAYOUT_DIR / f"{scenario_id}.jsonl"


def load_layout(scenario_id: str) -> Dict[str, Dict[str, float]]:
    p = _layout_path(scenario_id)
    if not p.exists():
        return {}
    try:
        lines = p.read_text().splitlines()
    except OSError:
        return {}
    result: Dict[str, Dict[str, float]] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in entry and "x" in entry and "y" in entry:
            result[entry["id"]] = {"x": entry["x"], "y": entry["y"]}
    return result


def save_layout(scenario_id: str, layouts: Dict[str, Dict[str, float]]) -> None:
    LAYOUT_DIR.mkdir(exist_ok=True)
    p = _layout_path(scenario_id)
    with open(p, "a") as f:
        for node_id, pos in layouts.items():
            f.write(json.dumps({"id": node_id, "x": pos["x"], "y": pos["y"]}) + "\n")


def compress_layout(scenario_id: str) -> None:
    """Rewrite the JSONL log keeping only the last entry per node.

    After a long editing session the log may contain hundreds of
    incremental drag positions.  Compressing discards every entry
    except the final x/y for each node — no information is lost
    because load_layout replays by last-write-wins.
    """
    p = _layout_path(scenario_id)
    if not p.exists():
        return
    lines = p.read_text().splitlines()
    last: Dict[str, str] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in entry:
            last[entry["id"]] = line
    p.write_text("\n".join(last.values()) + ("\n" if last else ""))


# --------------------------------------------------------------------------- #
# Session state                                                               #
# --------------------------------------------------------------------------- #

@dataclass
class SessionConfig:
    scenarios: Dict[str, Path]
    initial_scenario: str
    layout_dir: Path = LAYOUT_DIR


class Session:
    """One running engine + auto-loop. Hot-swappable scenarios via `reset`.

    A `PhaseDriver` plugs in to customise phase resolution and execution
    (e.g. world model primitives, hardware I/O).  Defaults to engine-only.
    """

    def __init__(
        self,
        config: SessionConfig,
        phase_driver: Optional[PhaseDriver] = None,
        goal_override: bool = False,
        parts: Optional[int] = None,
        phase_driver_factory: Optional[Callable[[str], Optional[PhaseDriver]]] = None,
    ) -> None:
        self.config = config
        self.scenario_id: str = config.initial_scenario
        self.parts: Optional[int] = parts
        # A per-scenario driver factory rebuilds the phase driver (e.g. the
        # world model) whenever the scenario changes. Without one, the
        # driver given at construction is reused across resets.
        self.phase_driver_factory = phase_driver_factory
        if phase_driver_factory is not None:
            phase_driver = phase_driver_factory(self.scenario_id)
        self.phase_driver: PhaseDriver = phase_driver or DefaultPhaseDriver()
        self.goal_override: bool = bool(goal_override)
        self.engine: PetriEngine = self._build_engine(self.scenario_id)
        self.engine.set_goal_override(self.goal_override)
        # Device registry + monitor: present only when the phase driver
        # provides a registry (e.g. WorldPhaseDriver's simulated adapters).
        self.device_registry: Optional[DeviceRegistry] = getattr(
            self.phase_driver, "registry", None
        )
        self.device_monitor: Optional[DeviceMonitor] = (
            DeviceMonitor(self, self.device_registry)
            if self.device_registry is not None else None
        )
        self._provision_devices()
        self.scheduler_name = "round_robin"
        self.scheduler: Scheduler = SCHEDULERS[self.scheduler_name]()
        # Pump (server-side timer) is orthogonal across two booleans:
        #   running         — the timer ticks the engine at `tick_ms`
        #   with_scheduler  — each tick the scheduler also fires one
        #                     enabled transition
        # → (False, _)        nothing happens automatically
        # → (True, False)     "Run": time advances, no transitions fire
        # → (True, True)      "Auto": full simulation
        # The pump is shared across all clients (this is a multi-user
        # system: any subscriber sees the same engine state via SSE).
        self.running = False
        self.with_scheduler = True
        self.tick_ms = 250
        self.pump_error: Optional[str] = None
        self._pump_task: Optional[asyncio.Task[None]] = None
        self._lock = asyncio.Lock()
        # Async push: each subscriber gets a queue with the latest snapshot.
        self._subscribers: List[asyncio.Queue[Dict[str, Any]]] = []
        # Stable per-process identity. Baked into every snapshot so a client
        # can detect when the backend was restarted underneath it (SSE
        # auto-reconnects; a fresh Session means counters/state were reset).
        self.session_id: str = uuid.uuid4().hex

    # ------------------------------------------------------------------ #
    def _build_engine(self, scenario_id: str) -> PetriEngine:
        if scenario_id not in self.config.scenarios:
            raise HTTPException(404, f"unknown scenario: {scenario_id}")
        net = load_scenario(self.config.scenarios[scenario_id])
        override_source_parts(net, self.parts)
        layouts = load_layout(scenario_id)
        if layouts:
            net = net.with_layout(layouts)
        return PetriEngine(net)

    def _provision_devices(self) -> None:
        """Validate and bind the net's declared device requirements."""
        if self.device_registry is None or not self.engine.net.devices:
            return
        provision(self.device_registry, self.engine.net.devices)

    # ------------------------------------------------------------------ #
    # Firing helpers with phase resolution                                #
    # ------------------------------------------------------------------ #
    def _fire_phased(
        self,
        t: Transition,
        consumed: List[Token],
        binding: Optional[Mapping[str, Token]] = None,
    ) -> TransitionInstance:
        """Resolve phases via driver, then fire engine.

        Pass *binding* when the caller already has the engine's own binding
        for these tokens; otherwise it is derived from them.
        """
        if binding is None:
            binding = PetriEngine.binding_for(t, consumed)
        inst = self.engine.fire(
            t.id, [tok.id for tok in consumed],
            phases=self.phase_driver.resolve_phases(t, consumed, binding),
        )
        self.phase_driver.after_fire(inst)
        return inst

    # ------------------------------------------------------------------ #
    # Subscriber fan-out                                                  #
    # ------------------------------------------------------------------ #
    def subscribe(self) -> asyncio.Queue[Dict[str, Any]]:
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=8)
        q.put_nowait(self.snapshot())
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Dict[str, Any]]) -> None:
        try:
            self._subscribers.remove(q)
        except ValueError:
            pass

    def _publish(self) -> None:
        snap = self.snapshot()
        for q in list(self._subscribers):
            # Drop oldest if the consumer is too slow — never block.
            if q.full():
                try: q.get_nowait()
                except asyncio.QueueEmpty: pass
            try: q.put_nowait(snap)
            except asyncio.QueueFull: pass

    # ------------------------------------------------------------------ #
    # Snapshot                                                            #
    # ------------------------------------------------------------------ #
    def snapshot(self) -> Dict[str, Any]:
        s = self.engine.snapshot()
        s = self.phase_driver.enrich_snapshot(s)
        s["session_id"] = self.session_id
        s["scenario"] = self.scenario_id
        s["scheduler"] = self.scheduler_name
        s["running"] = self.running
        s["with_scheduler"] = self.with_scheduler
        s["pump_error"] = self.pump_error
        s["phases_from"] = self.phase_driver.source_name
        # Backwards-compatible alias: clients that still read `auto`
        # see it iff a full simulation pump is running.
        s["auto"] = self.running and self.with_scheduler
        s["tick_ms"] = self.tick_ms
        if self.device_monitor is not None:
            for inst in s.get("instances", []):
                if inst.get("phase_command"):
                    prog = self.device_monitor.progress(inst["id"])
                    if prog is not None:
                        inst["command_progress"] = prog
        if self.device_registry is not None:
            s["devices"] = [
                {
                    "id": d.id,
                    "provider": d.provider,
                    "bound": self.device_registry.is_bound(d.id),
                    "commands": sorted(d.supported_commands()),
                }
                for d in sorted(self.device_registry.devices(), key=lambda d: d.id)
            ]
        return s

    # ------------------------------------------------------------------ #
    # Mutation API (called from FastAPI route handlers under self._lock)  #
    # ------------------------------------------------------------------ #
    def reset(self, scenario_id: Optional[str] = None) -> Optional[str]:
        """Reset the engine. Returns an optional note when a factory was
        configured but could not build a driver for the new scenario (e.g.
        --resolver given but the net has no `world:` block)."""
        if self.device_monitor is not None:
            self.device_monitor.cancel_all()
        note: Optional[str] = None
        if scenario_id is not None:
            self.scenario_id = scenario_id
            if self.phase_driver_factory is not None:
                driver = self.phase_driver_factory(self.scenario_id)
                if driver is None:
                    note = (
                        f"scenario {scenario_id!r} has no world: block — "
                        f"ignoring --resolver (running engine-only)"
                    )
                self.phase_driver = driver or DefaultPhaseDriver()
        self.phase_driver.reset()
        self.engine = self._build_engine(self.scenario_id)
        self.engine.set_goal_override(self.goal_override)
        # The driver rebuilt its world; re-read its (fresh) registry.
        self.device_registry = getattr(self.phase_driver, "registry", None)
        if self.device_registry is None:
            self.device_monitor = None
        elif self.device_monitor is None:
            self.device_monitor = DeviceMonitor(self, self.device_registry)
        else:
            self.device_monitor.registry = self.device_registry
        self._provision_devices()
        self.pump_error = None
        return note

    def set_scheduler(self, name: str) -> None:
        if name not in SCHEDULERS:
            raise HTTPException(400, f"unknown scheduler: {name}")
        self.scheduler_name = name
        self.scheduler = SCHEDULERS[name]()


# --------------------------------------------------------------------------- #
# Pump loop                                                                    #
# --------------------------------------------------------------------------- #
#
# One server-side timer per Session. While `running` is true the loop ticks
# the engine at `tick_ms`, optionally also asking the scheduler to fire one
# enabled transition each tick. Splitting the two responsibilities means
# clients can advance time (e.g. to satisfy a min_age dwell guard) without
# provoking the scheduler to fire other transitions.
#
# This is a multi-user system: every connected client observes the same
# pump via the SSE stream; toggling Run / Auto from one tab affects all.

def _step_once(session: "Session") -> None:
    """One pump iteration: optionally fire a scheduled transition, then tick."""
    if session.with_scheduler:
        choice = session.scheduler.choose(session.engine.enabled_transitions())
        if choice is not None:
            t, consumed = choice
            try:
                session._fire_phased(t, consumed)
            except RuntimeError:
                logger.warning(
                    "pump tried to fire %s but it was no longer enabled "
                    "(likely raced with a manual fire)", t.id,
                )
    session.phase_driver.before_tick(session.engine)
    session.engine.tick()
    session.phase_driver.log_state(session.engine)
    if session.device_monitor is not None:
        session.device_monitor.dispatch()


def _is_idle(session: "Session") -> bool:
    """Pump can stop autonomously only when nothing is happening AND
    nothing further could happen via the scheduler.

    Tick-only Run mode is deliberately not idle-sensitive: it is a
    shared clock that should keep advancing until the user stops it, so
    transitions fired later can progress automatically.
    """
    if not session.with_scheduler:
        return False
    eng = session.engine
    running = any(i.state.value == "running" for i in eng.instances.values())
    if running:
        return False
    return not eng.enabled_transitions()


async def pump_loop(session: "Session") -> None:
    try:
        while session.running:
            async with session._lock:
                try:
                    _step_once(session)
                except Exception:
                    session.pump_error = traceback.format_exc()
                    logger.error(
                        "pump crashed at tick %d:\n%s",
                        session.engine.clock, session.pump_error,
                    )
                    session.running = False
                if _is_idle(session):
                    session.running = False
                session._publish()
                if not session.running:
                    return
            await asyncio.sleep(session.tick_ms / 1000.0)
    except asyncio.CancelledError:
        pass


async def stop_pump(session: "Session") -> None:
    session.running = False
    task = session._pump_task
    if task is not None:
        task.cancel()
        try:
            await task
        except BaseException:
            pass
        session._pump_task = None


# --------------------------------------------------------------------------- #
# Pydantic request bodies                                                     #
# --------------------------------------------------------------------------- #

class FireRequest(BaseModel):
    transition_id: str
    token_ids: Optional[List[str]] = None


class ResetRequest(BaseModel):
    scenario: Optional[str] = None


class SchedulerRequest(BaseModel):
    name: str


class PumpRequest(BaseModel):
    """Configure the server-side pump.

    `enabled`        — start/stop the timer.
    `with_scheduler` — if True, each tick also fires a scheduler choice
                       (full simulation ≡ "Auto"). If False, time
                       advances but no transitions fire (≡ "Run").
    `tick_ms`        — update the cadence; persisted across toggles.
    All fields are optional so a client can adjust one knob at a time.
    """
    enabled: Optional[bool] = None
    with_scheduler: Optional[bool] = None
    tick_ms: Optional[int] = None


class LayoutRequest(BaseModel):
    layouts: Dict[str, Dict[str, float]]


class ManualResourceRequest(BaseModel):
    resource_id: str
    manual: bool


class GoalOverrideRequest(BaseModel):
    goal_override: bool


# --------------------------------------------------------------------------- #
# App factory                                                                 #
# --------------------------------------------------------------------------- #

def create_app(
    scenario: str = "machine_tending",
    phase_driver: Optional[PhaseDriver] = None,
    goal_override: bool = False,
    parts: Optional[int] = None,
    phase_driver_factory: Optional[Callable[[str], Optional[PhaseDriver]]] = None,
) -> FastAPI:
    scenarios = list_scenarios()
    if scenario not in scenarios:
        # Pick any available — keeps `python -m petri` from crashing in a
        # fresh checkout that hasn't shipped a particular scenario yet.
        scenario = next(iter(scenarios))
    config = SessionConfig(scenarios=scenarios, initial_scenario=scenario)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await stop_pump(app.state.session)

    app = FastAPI(title="petri", version="0.2", lifespan=lifespan)
    app.state.session = Session(
        config, phase_driver=phase_driver, goal_override=goal_override,
        parts=parts, phase_driver_factory=phase_driver_factory,
    )

    # ------------------------------------------------------------------ #
    # Read API                                                            #
    # ------------------------------------------------------------------ #
    @app.get("/api/scenarios")
    def list_all() -> Dict[str, Dict[str, str]]:
        out: Dict[str, Dict[str, str]] = {}
        for sid, path in scenarios.items():
            net = load_scenario(path)
            out[sid] = {"id": sid, "name": net.name, "description": net.description}
        return out

    @app.get("/api/state")
    def get_state() -> Dict[str, Any]:
        return app.state.session.snapshot()

    @app.get("/api/events")
    def get_events() -> Dict[str, Any]:
        eng = app.state.session.engine
        return {"events": eng.events.to_list(), "count": len(eng.events)}

    @app.get("/api/history/{seq}")
    def get_history(seq: int) -> Dict[str, Any]:
        try:
            return app.state.session.engine.history_frame(seq)
        except IndexError as e:
            raise HTTPException(404, str(e))

    # ------------------------------------------------------------------ #
    # Server-Sent Events stream                                          #
    # ------------------------------------------------------------------ #
    @app.get("/api/stream")
    async def stream(request: Request) -> EventSourceResponse:
        session: Session = app.state.session
        q = session.subscribe()

        async def gen() -> AsyncIterator[Dict[str, str]]:
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    snap = await q.get()
                    yield {"event": "state", "data": json.dumps(snap)}
            finally:
                session.unsubscribe(q)

        return EventSourceResponse(gen())

    # ------------------------------------------------------------------ #
    # Mutation API                                                       #
    # ------------------------------------------------------------------ #
    @app.post("/api/fire")
    async def fire(req: FireRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        async with session._lock:
            t = session.engine.net.transitions[req.transition_id]
            consumed, binding = _resolve_binding(session.engine, t, req.token_ids)
            inst = session._fire_phased(t, consumed, binding)
            if session.device_monitor is not None:
                session.device_monitor.dispatch()
            session._publish()
            return {"status": "accepted", "instance_id": inst.id}

    @app.post("/api/tick")
    async def tick_endpoint() -> Dict[str, Any]:
        """Advance the engine clock by one tick. No firing.

        This is the verb that ages tokens (so dwell-time guards can
        eventually be satisfied) and progresses running phases without
        provoking the scheduler. Pair this with explicit clicks to
        fire transitions for fully manual stepping.
        """
        session: Session = app.state.session
        async with session._lock:
            session.phase_driver.before_tick(session.engine)
            session.engine.tick()
            session.phase_driver.log_state(session.engine)
            session._publish()
            return {"status": "accepted"}

    @app.post("/api/step")
    async def step() -> Dict[str, Any]:
        """Fire one scheduled transition AND tick once.

        This is exactly one iteration of the pump in `with_scheduler`
        mode — Step and Auto produce identical traces, so the manual
        button stays a faithful single-step of the simulation.
        """
        session: Session = app.state.session
        async with session._lock:
            _step_once(session)
            session._publish()
            return {"status": "accepted"}

    @app.post("/api/complete-phase/{instance_id}")
    async def complete_phase(instance_id: str) -> Dict[str, Any]:
        session: Session = app.state.session
        async with session._lock:
            try:
                session.engine.complete_phase(instance_id)
            except (KeyError, RuntimeError) as e:
                raise HTTPException(400, str(e))
            session._publish()
            return {"status": "accepted"}

    @app.post("/api/reset")
    async def reset(req: ResetRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        await stop_pump(session)
        async with session._lock:
            note = session.reset(req.scenario)
            session._publish()
            resp: Dict[str, Any] = {"status": "accepted"}
            if note:
                resp["note"] = note
            return resp

    @app.post("/api/scheduler")
    async def set_scheduler(req: SchedulerRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        session.set_scheduler(req.name)
        session._publish()
        return {"status": "accepted"}

    @app.post("/api/auto")
    async def configure_pump(req: PumpRequest) -> Dict[str, Any]:
        """Configure the server-side pump.

        Endpoint kept under \"/api/auto\" for backwards compatibility —
        the request body now exposes both knobs (`enabled`,
        `with_scheduler`) so a single endpoint covers Auto, Run, Tick
        cadence and Step cadence.
        """
        session: Session = app.state.session
        if req.tick_ms is not None:
            session.tick_ms = max(20, int(req.tick_ms))
        if req.with_scheduler is not None:
            session.with_scheduler = bool(req.with_scheduler)
        if req.enabled is not None:
            if req.enabled and not session.running:
                session.pump_error = None
                session.running = True
                session._pump_task = asyncio.create_task(pump_loop(session))
            elif not req.enabled and session.running:
                await stop_pump(session)
        session._publish()
        return {"status": "accepted"}

    @app.post("/api/manual-resource")
    async def manual_resource(req: ManualResourceRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        async with session._lock:
            session.engine.set_manual_resource(req.resource_id, req.manual)
            session._publish()
            return {"status": "accepted"}

    @app.post("/api/goal-override")
    async def set_goal_override(req: GoalOverrideRequest) -> Dict[str, Any]:
        """Lift or restore the `@goal` gates (the decision table is still
        consulted and the latched goal still reported, just not enforced)."""
        session: Session = app.state.session
        async with session._lock:
            session.goal_override = req.goal_override
            session.engine.set_goal_override(req.goal_override)
            session._publish()
            return {"status": "accepted"}

    @app.get("/api/layout")
    async def get_layout(scenario: Optional[str] = None) -> Dict[str, Any]:
        sid = scenario or app.state.session.scenario_id
        return {"scenario": sid, "layouts": load_layout(sid)}

    @app.post("/api/layout")
    async def set_layout(req: LayoutRequest, scenario: Optional[str] = None) -> Dict[str, Any]:
        session: Session = app.state.session
        sid = scenario or session.scenario_id
        save_layout(sid, req.layouts)
        async with session._lock:
            # Re-apply layout to the running engine so changes show up live.
            session.engine.net = session.engine.net.with_layout(req.layouts)
            session._publish()
        return {"scenario": sid, "saved": True}

    @app.post("/api/layout/save-to-yaml")
    async def save_layout_to_yaml(scenario: Optional[str] = None) -> Dict[str, Any]:
        session: Session = app.state.session
        sid = scenario or session.scenario_id
        path = session.config.scenarios.get(sid)
        if path is None:
            raise HTTPException(404, f"unknown scenario: {sid}")
        dump_scenario(session.engine.net, path)
        return {"scenario": sid, "saved": True}

    @app.post("/api/layout/compress")
    async def compress_layout_endpoint(scenario: Optional[str] = None) -> Dict[str, Any]:
        session: Session = app.state.session
        sid = scenario or session.scenario_id
        compress_layout(sid)
        return {"scenario": sid, "compressed": True}

    # ------------------------------------------------------------------ #
    # Static / SPA                                                       #
    # ------------------------------------------------------------------ #
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    return app
