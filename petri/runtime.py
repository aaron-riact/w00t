"""The engine runtime — a Session, its device monitor, and the pump.

Transport-free by construction: nothing here knows about HTTP. `petri.server`
wraps a Session in FastAPI routes and an SSE stream; `petri.headless` drives
the same Session straight to stdout. Both are harnesses over this module.

A Session owns one PetriEngine plus the machinery that keeps it moving:

    PhaseDriver     pluggable backend supplying the devices commands go to
    DeviceMonitor   issues command phases and completes them when they land
    pump_loop       the server-side timer that ticks (and optionally fires)
"""
from __future__ import annotations

import asyncio
import logging
import traceback
import uuid
from abc import ABC
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .engine import InstanceState, PetriEngine, TransitionInstance
from .layout import LAYOUT_DIR, load_layout
from .rhythm import BATCH_HORIZON, Rhythm
from .safety import SafeSet, list_workflows, load_workflow
from .scenarios import load_scenario, override_source_parts
from .scheduler import EnabledEntry, FirstAvailable, RandomChoice, RoundRobin, Scheduler
from .tokens import Token
from device.base import (
    Command, CommandHandle, CommandStatus, DeviceError, DeviceRegistry, provision,
)
from device.mock import mock_registry


logger = logging.getLogger(__name__)


SCHEDULERS: Dict[str, type[Scheduler]] = {
    "first": FirstAvailable,
    "random": RandomChoice,
    "round_robin": RoundRobin,
}
# How each scheduler is named where a person reads why a move comes next.
SCHEDULER_NAMES = {"first": "first available", "random": "random choice",
                   "round_robin": "round robin"}


class UnknownScenario(LookupError):
    """A scenario id that is not in the session's catalogue.

    A plain exception rather than an HTTPException: the Session is driven
    headless as well as over HTTP, and only the route knows what a 404 is.
    """


# --------------------------------------------------------------------------- #
# PhaseDriver — pluggable transition execution backend                        #
# --------------------------------------------------------------------------- #

class PhaseDriver(ABC):
    """Pluggable backend for a Session.

    A backend supplies the devices commands are dispatched to
    (`registry`), and reports on whatever sits behind them
    (`enrich_snapshot`, `log_state`). It has no say in what phases a
    transition runs: those are declared by the net and bound by the
    engine at fire time.

    `source_name` names what is behind the devices; the UI shows it beside
    the phase count."""

    source_name = "stand-ins"

    def reset(self) -> None:
        """Reset backend state so a subsequent simulation starts clean."""
        pass

    def log_state(self, engine: PetriEngine) -> None:
        """Emit a human-readable status line (e.g. world state)."""
        pass

    def enrich_snapshot(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        return snapshot


def _command_dict(command: Optional[Command]) -> Optional[Dict[str, Any]]:
    if command is None:
        return None
    return {"name": command.name, "args": dict(command.args)}


class NullBackend(PhaseDriver):
    """No backend. The Session fills the registry with stand-ins, so commands
    still dispatch and complete — they just actuate nothing."""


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
        # device id -> the last command the device accepted. Latched on issue,
        # never cleared: between commands an arm still carries the TCP it was
        # last told to use, and that is a fact the control system owns. Reading
        # it back off the world would only work in simulation.
        self._last: Dict[str, Command] = {}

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
            command = Command(phase.command.name, phase.command.args)
            try:
                device = self.registry.get(phase.command.device_id)
                handle = device.issue(command)
            except DeviceError as e:
                engine.fail(inst.id, str(e))
                continue
            if handle.status() is CommandStatus.FAILED:
                # Refused at issue (precondition): nothing moved, so there
                # is nothing to watch — and nothing to latch below.
                result = handle.result()
                engine.fail(inst.id,
                            result.message if result else "command refused")
                continue
            # Latch only what the device accepted — a refused command never
            # moved anything, so it must not appear as the device's state.
            self._last[phase.command.device_id] = command
            self._in_flight[inst.id] = handle
            task = asyncio.create_task(self._watch(inst.id, handle))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _watch(self, instance_id: str, handle: "CommandHandle") -> None:
        """Follow one command to its end, republishing as it progresses.

        Consumes the event stream rather than only awaiting the result. A
        device publishes progress several times per command; awaiting only
        the terminal result meant none of it ever reached a client, so a
        progress bar showed whichever value happened to be latched when an
        unrelated pump tick took a snapshot.
        """
        async for event in handle.events():
            if event.status is not CommandStatus.RUNNING:
                break
            # `_start` emits a RUNNING event with no progress yet; the
            # dispatch that created this watcher already published that.
            if event.progress is not None:
                async with self.session._lock:
                    self.session._publish()

        result = handle.result()
        async with self.session._lock:
            # Publish the terminal value while the handle is still in flight,
            # so a client sees the command reach 100% before the phase
            # advances out from under it.
            self.session._publish()
            self._in_flight.pop(instance_id, None)
            inst = self.session.engine.instances.get(instance_id)
            if inst is None or inst.state is not InstanceState.RUNNING:
                return
            if result is not None and result.status is CommandStatus.SUCCEEDED:
                self.session.engine.complete_command_phase(instance_id)
            else:
                message = result.message if result is not None else ""
                self.session.engine.fail(instance_id, message or "command failed")
            self.dispatch()
            self.session._publish()

    def progress(self, instance_id: str) -> Optional[float]:
        handle = self._in_flight.get(instance_id)
        return handle.progress() if handle is not None else None

    def last_command(self, device_id: str) -> Optional[Command]:
        """The last command this device accepted — running or finished."""
        return self._last.get(device_id)

    def cancel_all(self) -> None:
        for handle in self._in_flight.values():
            handle.cancel()
        self._in_flight.clear()
        for task in list(self._tasks):
            task.cancel()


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
        stand_in_duration: Optional[float] = None,
        workflow: Optional[str] = None,
    ) -> None:
        self.config = config
        self.scenario_id: str = config.initial_scenario
        self.parts: Optional[int] = parts
        # How long a stand-in takes to "do" a command. Paced for the eye by
        # default; a headless run passes 0 for the same reason it zeroes the
        # world adapters' durations — nobody is watching.
        self.stand_in_duration = stand_in_duration
        # A per-scenario driver factory rebuilds the phase driver (e.g. the
        # world model) whenever the scenario changes. Without one, the
        # driver given at construction is reused across resets.
        self.phase_driver_factory = phase_driver_factory
        if phase_driver_factory is not None:
            phase_driver = phase_driver_factory(self.scenario_id)
        self.phase_driver: PhaseDriver = phase_driver or NullBackend()
        self.goal_override: bool = bool(goal_override)
        # Opt-in: a workflow's safe set filters every firing, the pump's and
        # the operator's. It applies only while its own net is running; with
        # none, nothing here changes how a scenario runs.
        self.workflow: Optional[str] = workflow
        self.safety: Optional[SafeSet] = self._safety_for(self.scenario_id)
        self.rhythm: Optional[Rhythm] = self._rhythm_for(self.safety)
        self.engine: PetriEngine = self._build_engine(self.scenario_id)
        self.engine.set_goal_override(self.goal_override)
        # Every configuration has a registry, so every configuration dispatches
        # commands the same way. The phase driver supplies one when it has a
        # backend (WorldPhaseDriver's simulated adapters); otherwise the net's
        # declared requirements are filled with stand-ins.
        self.device_registry: DeviceRegistry = self._registry_for_driver()
        self.device_monitor: DeviceMonitor = DeviceMonitor(
            self, self.device_registry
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
        # Engine generation, bumped by reset(). This is a multi-user system:
        # any client can reset, and every other client's event log, SVG and
        # animations derive from the generation that just died — the id lets
        # them notice and start fresh, exactly as they do for a new session.
        self.generation: int = 0

    # ------------------------------------------------------------------ #
    def _build_engine(self, scenario_id: str) -> PetriEngine:
        if scenario_id not in self.config.scenarios:
            raise UnknownScenario(f"unknown scenario: {scenario_id}")
        net = load_scenario(self.config.scenarios[scenario_id])
        override_source_parts(net, self.parts)
        # The batch this engine starts with: what the batch plan is shown for.
        source = self.safety.source if self.safety is not None else "source"
        self.batch_size = len(net.places[source].tokens) if source in net.places else 0
        layouts = load_layout(scenario_id)
        if layouts:
            net = net.with_layout(layouts)
        return PetriEngine(net)

    def _safety_for(self, scenario_id: str) -> Optional[SafeSet]:
        if self.workflow is None:
            return None
        workflows = list_workflows()
        if self.workflow not in workflows:
            raise ValueError(f"unknown workflow {self.workflow!r} (known: {sorted(workflows)})")
        safety = load_workflow(workflows[self.workflow])
        return safety if safety.scenario == scenario_id else None

    @staticmethod
    def _rhythm_for(safety: Optional[SafeSet]) -> Optional[Rhythm]:
        """The timed plan, built only for a workflow that prefers throughput."""
        if safety is None or safety.prefer != "throughput":
            return None
        return Rhythm(safety)

    def _registry_for_driver(self) -> DeviceRegistry:
        """The driver's own registry, or stand-ins for the net's requirements.

        A configuration with no device backend still gets a registry, so a
        declared command phase is dispatched and completed through the same
        DeviceMonitor as a simulated or real one — it simply actuates nothing.
        """
        registry = getattr(self.phase_driver, "registry", None)
        if registry is not None:
            return registry
        if self.stand_in_duration is None:
            return mock_registry(self.engine.net.devices)
        return mock_registry(self.engine.net.devices,
                             duration=self.stand_in_duration)

    def _provision_devices(self) -> None:
        """Validate and bind the net's declared device requirements."""
        if self.engine.net.devices:
            provision(self.device_registry, self.engine.net.devices)

    # ------------------------------------------------------------------ #
    # Firing                                                              #
    # ------------------------------------------------------------------ #
    def allowed(self) -> List[EnabledEntry]:
        """The enabled set, less what the workflow's safe set holds back."""
        enabled = self.engine.enabled_transitions()
        return self.safety.filter(self.engine, enabled) if self.safety else enabled

    def scheduled(self) -> List[EnabledEntry]:
        """What the pump's scheduler chooses from: the allowed moves, narrowed
        by the workflow's preference. Empty with nothing running means no
        delivery is left to make — supply ran out — and the pump idles
        rather than wander.

        A goal table and a preference answer the same question — which
        allowed move next — and an active goal table is the author's
        explicit answer, so it wins: the preference applies only where the
        net has no goal table or it is lifted."""
        return self._schedule()[0]

    def _schedule(self) -> Tuple[List[EnabledEntry], Optional[str]]:
        """scheduled(), and which preference narrowed it — the one decision
        the pump acts on and the UI explains, so the two cannot differ."""
        allowed = self.allowed()
        if self.safety is None or self.safety.prefer is None:
            return allowed, None
        if self.engine.net.goals and not self.engine.goal_override:
            return allowed, None
        if self.rhythm is not None:
            # Near the end of a batch, its exact fastest finish; before that,
            # the steady rhythm the finish converges to.
            left = len(self.engine.net.places[self.safety.source].tokens)
            if left <= BATCH_HORIZON:
                finish = self.rhythm.batch_moves(self.engine, allowed)
                if finish is not None:
                    return finish, "batch"
            best = self.rhythm.best_moves(self.engine, allowed)
            if best is not None:
                return best, "throughput"
            # Neither plan can say from here: steer by moves.
            return self.safety.fewest_moves(self.engine, allowed), "fewest_moves_standing_in"
        return self.safety.fewest_moves(self.engine, allowed), "fewest_moves"

    def next_move(self) -> Dict[str, Any]:
        """What the pump's next step would fire, and what decided it.

        `transition` is the move, or None when it cannot be known ahead (the
        random scheduler) or nothing will fire; `among` is what the scheduler
        chooses from; `by` names the mechanism that settled it; `why` says so
        in a sentence. The chain it reports is the pump's own: the goal table
        decides what is enabled, the workflow blocks, a preference narrows,
        the scheduler picks."""
        entries, narrowed = self._schedule()
        among = [t.id for t, _ in entries]
        pick = self.scheduler.peek(entries)
        picker = SCHEDULER_NAMES[self.scheduler_name]
        left = (len(self.engine.net.places[self.safety.source].tokens)
                if self.safety is not None else 0)
        preference = {
            "batch": f"the fastest finish of the batch, {left} part{'s' * (left != 1)} "
                     f"left in the source",
            "throughput": "the throughput plan's best move",
            "fewest_moves": "on the shortest path to the next delivery",
            "fewest_moves_standing_in": "on the shortest path to the next delivery — "
                                        "neither the batch plan nor the rhythm "
                                        "knows where the cell stands",
        }
        running = any(i.state is InstanceState.RUNNING for i in self.engine.instances.values())
        if not among:
            by = narrowed or self.scheduler_name
            why = ("waits for what is running to land" if running
                   else "nothing can fire — the pump rests")
            if narrowed == "throughput" and running:
                why = "the throughput plan waits for what is running to land"
        elif narrowed is not None:
            by = narrowed
            why = preference[narrowed]
            if len(among) > 1:
                why += f"; {picker} picks among {len(among)} equally good moves"
        else:
            by = self.scheduler_name
            why = (f"random choice: any of {len(among)} allowed moves" if pick is None
                   else f"{picker}'s pick among {len(among)} allowed move{'s' * (len(among) > 1)}")
        if self.engine.net.goals and not self.engine.goal_override:
            why += f"; the goal table (goal {self.engine.goal}) decides what is enabled"
        return {"transition": pick[0].id if pick else None, "among": among,
                "by": by, "why": why}

    def blocked(self) -> Dict[str, str]:
        """Enabled transitions the workflow holds back, and why."""
        if self.safety is None:
            return {}
        allowed = {t.id for t, _ in self.allowed()}
        return {
            t.id: self.safety.verdict(self.engine, t.id, [tok.id for tok in bindings[0][0]])
            for t, bindings in self.engine.enabled_transitions() if t.id not in allowed
        }

    def fire(
        self, transition_id: str, token_ids: Optional[List[str]] = None,
    ) -> TransitionInstance:
        """Fire through the engine.

        The engine resolves the binding and binds the phases itself; a
        stale `token_ids` (its tokens already consumed) raises rather than
        silently firing a different binding. Under a workflow a move it
        holds back raises too, saying why; with no binding named, the first
        one it allows is fired.
        """
        if self.safety is not None:
            if token_ids is None:
                allowed = {t.id: bindings for t, bindings in self.allowed()}
                blocked = self.blocked()
                if transition_id in allowed:
                    token_ids = [tok.id for tok in allowed[transition_id][0][0]]
                elif transition_id in blocked:
                    raise RuntimeError(f"{transition_id!r} is blocked: {blocked[transition_id]}")
            else:
                why = self.safety.verdict(self.engine, transition_id, token_ids)
                if why is not None:
                    raise RuntimeError(f"{transition_id!r} is blocked: {why}")
        return self.engine.fire(transition_id, token_ids)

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
        # The publisher is the event-delta buffer's one consumer: drain even
        # with nobody listening, or the buffer grows for the life of a
        # headless run.
        pending = self.engine.drain_events()
        # Building a snapshot is the expensive part, and progress events now
        # publish several times per command. With nobody listening (a headless
        # run, or a server with no browser open) there is nothing to build for.
        if not self._subscribers:
            return
        snap = self.snapshot()
        snap["events"] = pending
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
        s["generation"] = self.generation
        s["scenario"] = self.scenario_id
        s["scheduler"] = self.scheduler_name
        s["running"] = self.running
        s["with_scheduler"] = self.with_scheduler
        s["pump_error"] = self.pump_error
        s["phases_from"] = self.phase_driver.source_name
        s["tick_ms"] = self.tick_ms
        s["workflow"] = self.workflow if self.safety is not None else None
        s["blocked"] = self.blocked()
        s["next"] = self.next_move()
        for inst in s.get("instances", []):
            if inst.get("phase_command"):
                prog = self.device_monitor.progress(inst["id"])
                if prog is not None:
                    inst["command_progress"] = prog
        s["devices"] = [
            {
                "id": d.id,
                "provider": d.provider,
                "bound": self.device_registry.is_bound(d.id),
                "commands": sorted(d.supported_commands()),
                # What we last told this device to do. Persists after the
                # command finishes, so the UI can show standing state (an
                # arm's TCP) and not just momentary activity.
                "last_command": _command_dict(
                    self.device_monitor.last_command(d.id)),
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
        --world given but the net has no `world:` block)."""
        self.device_monitor.cancel_all()
        note: Optional[str] = None
        if scenario_id is not None and scenario_id != self.scenario_id:
            self.safety = self._safety_for(scenario_id)
            self.rhythm = self._rhythm_for(self.safety)
        if scenario_id is not None:
            self.scenario_id = scenario_id
            if self.phase_driver_factory is not None:
                driver = self.phase_driver_factory(self.scenario_id)
                if driver is None:
                    note = (
                        f"scenario {scenario_id!r} has no world: block — "
                        f"ignoring --world (dispatching to stand-ins)"
                    )
                self.phase_driver = driver or NullBackend()
        self.phase_driver.reset()
        self.engine = self._build_engine(self.scenario_id)
        self.engine.set_goal_override(self.goal_override)
        # The driver rebuilt its world; re-read its (fresh) registry, or build
        # fresh stand-ins for the new scenario's requirements. A fresh monitor
        # with it: the old one's latched last-commands describe devices that
        # no longer exist, and cancel_all above already killed its watchers.
        self.device_registry = self._registry_for_driver()
        self.device_monitor = DeviceMonitor(self, self.device_registry)
        self._provision_devices()
        self.pump_error = None
        self.generation += 1
        return note

    def set_scheduler(self, name: str) -> None:
        if name not in SCHEDULERS:
            raise ValueError(f"unknown scheduler: {name}")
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

def _step_once(session: "Session", *, fire: bool = True) -> None:
    """One pump iteration: fire the scheduled transition, then tick.

    `fire` is the caller's to say. The pump passes its mode — Run ticks
    without firing — but Step always fires: reading the pump's flag here
    made Step a bare tick for good once Run had been pressed."""
    if fire:
        choice = session.scheduler.choose(session.scheduled())
        if choice is not None:
            t, consumed = choice
            try:
                session.fire(t.id, [tok.id for tok in consumed])
            except RuntimeError:
                logger.warning(
                    "pump tried to fire %s but it was no longer enabled "
                    "(likely raced with a manual fire)", t.id,
                )
    session.engine.tick()
    session.phase_driver.log_state(session.engine)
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
    return not session.scheduled()


async def pump_loop(session: "Session", max_steps: Optional[int] = None) -> None:
    """Tick the session until it goes idle, crashes, or is stopped.

    `max_steps` bounds the number of iterations. The server never sets it —
    its pump runs until a client stops it — but a headless run needs a way
    to give up on a net that will not settle.
    """
    steps = 0
    try:
        while session.running:
            if max_steps is not None and steps >= max_steps:
                session.running = False
                return
            steps += 1
            async with session._lock:
                try:
                    _step_once(session, fire=session.with_scheduler)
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

