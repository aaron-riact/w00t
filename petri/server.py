"""FastAPI app — REST + Server-Sent Events on top of the engine.

Single Python command runs both backend and SPA frontend:

    python -m petri                            # 127.0.0.1:8000
    python -m petri --port 9000 --scenario wash_heavy

Layout persistence: when the user edits node positions in the UI, the
positions for that scenario are saved to a hidden file
`./.petri-layout/{scenario}.json` and loaded automatically next time.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from .engine import PetriEngine
from .scenarios import list_scenarios, load_scenario
from .scheduler import FirstAvailable, RandomChoice, RoundRobin, Scheduler


STATIC_DIR = Path(__file__).parent / "static"
LAYOUT_DIR = Path(".petri-layout")


SCHEDULERS: Dict[str, type[Scheduler]] = {
    "first": FirstAvailable,
    "random": RandomChoice,
    "round_robin": RoundRobin,
}


# --------------------------------------------------------------------------- #
# Layout persistence (very small file-backed JSON)                            #
# --------------------------------------------------------------------------- #

def _layout_path(scenario_id: str) -> Path:
    return LAYOUT_DIR / f"{scenario_id}.json"


def load_layout(scenario_id: str) -> Dict[str, Dict[str, float]]:
    p = _layout_path(scenario_id)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_layout(scenario_id: str, layouts: Dict[str, Dict[str, float]]) -> None:
    LAYOUT_DIR.mkdir(exist_ok=True)
    _layout_path(scenario_id).write_text(json.dumps(layouts, indent=2))


# --------------------------------------------------------------------------- #
# Session state                                                               #
# --------------------------------------------------------------------------- #

@dataclass
class SessionConfig:
    scenarios: Dict[str, Path]
    initial_scenario: str
    layout_dir: Path = LAYOUT_DIR


class Session:
    """One running engine + auto-loop. Hot-swappable scenarios via `reset`."""

    def __init__(self, config: SessionConfig) -> None:
        self.config = config
        self.scenario_id: str = config.initial_scenario
        self.engine: PetriEngine = self._build_engine(self.scenario_id)
        self.scheduler_name = "round_robin"
        self.scheduler: Scheduler = SCHEDULERS[self.scheduler_name]()
        self.auto = False
        self.tick_ms = 250
        self._auto_task: Optional[asyncio.Task[None]] = None
        self._lock = asyncio.Lock()
        # Async push: each subscriber gets a queue with the latest snapshot.
        self._subscribers: List[asyncio.Queue[Dict[str, Any]]] = []

    # ------------------------------------------------------------------ #
    def _build_engine(self, scenario_id: str) -> PetriEngine:
        if scenario_id not in self.config.scenarios:
            raise HTTPException(404, f"unknown scenario: {scenario_id}")
        net = load_scenario(self.config.scenarios[scenario_id])
        layouts = load_layout(scenario_id)
        if layouts:
            net = net.with_layout(layouts)
        return PetriEngine(net)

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
        s["scenario"] = self.scenario_id
        s["scheduler"] = self.scheduler_name
        s["auto"] = self.auto
        s["tick_ms"] = self.tick_ms
        return s

    # ------------------------------------------------------------------ #
    # Mutation API (called from FastAPI route handlers under self._lock)  #
    # ------------------------------------------------------------------ #
    def reset(self, scenario_id: Optional[str] = None) -> None:
        if scenario_id is not None:
            self.scenario_id = scenario_id
        self.engine = self._build_engine(self.scenario_id)

    def set_scheduler(self, name: str) -> None:
        if name not in SCHEDULERS:
            raise HTTPException(400, f"unknown scheduler: {name}")
        self.scheduler_name = name
        self.scheduler = SCHEDULERS[name]()


# --------------------------------------------------------------------------- #
# Auto-run loop                                                                #
# --------------------------------------------------------------------------- #

async def auto_loop(session: Session) -> None:
    """Drive the engine forward until both queue AND running set are idle.

    We stop ONLY when there are no enabled transitions AND no running
    instances — the previous bug stopped as soon as nothing was firing
    in the same iteration as nothing was running."""
    try:
        while session.auto:
            async with session._lock:
                choice = session.scheduler.choose(session.engine.enabled_transitions())
                if choice is not None:
                    t, consumed = choice
                    try:
                        session.engine.fire(t.id, [tok.id for tok in consumed])
                    except RuntimeError:
                        pass  # someone else fired in the meantime
                session.engine.step()
                running = any(
                    i.state.value == "running"
                    for i in session.engine.instances.values()
                )
                still_enabled = bool(session.engine.enabled_transitions())
                if not running and not still_enabled:
                    session.auto = False
                session._publish()
                if not session.auto:
                    return
            await asyncio.sleep(session.tick_ms / 1000.0)
    except asyncio.CancelledError:
        pass


async def stop_auto(session: Session) -> None:
    session.auto = False
    task = session._auto_task
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, BaseException):
            pass
        session._auto_task = None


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


class AutoRequest(BaseModel):
    enabled: bool
    tick_ms: Optional[int] = None


class LayoutRequest(BaseModel):
    layouts: Dict[str, Dict[str, float]]


class ManualResourceRequest(BaseModel):
    resource_id: str
    manual: bool


# --------------------------------------------------------------------------- #
# App factory                                                                 #
# --------------------------------------------------------------------------- #

def create_app(scenario: str = "machine_tending") -> FastAPI:
    scenarios = list_scenarios()
    if scenario not in scenarios:
        # Pick any available — keeps `python -m petri` from crashing in a
        # fresh checkout that hasn't shipped a particular scenario yet.
        scenario = next(iter(scenarios))
    config = SessionConfig(scenarios=scenarios, initial_scenario=scenario)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await stop_auto(app.state.session)

    app = FastAPI(title="petri", version="0.2", lifespan=lifespan)
    app.state.session = Session(config)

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
            try:
                inst = session.engine.fire(req.transition_id, req.token_ids)
            except (RuntimeError, KeyError) as e:
                raise HTTPException(400, str(e))
            session._publish()
            return {"instance_id": inst.id, "state": session.snapshot()}

    @app.post("/api/step")
    async def step() -> Dict[str, Any]:
        """One unified step: fire a scheduled transition AND tick once.

        This is the same operation the auto-loop performs each iteration,
        so Step and Auto stay conceptually identical."""
        session: Session = app.state.session
        async with session._lock:
            choice = session.scheduler.choose(session.engine.enabled_transitions())
            if choice is not None:
                t, consumed = choice
                try:
                    session.engine.fire(t.id, [tok.id for tok in consumed])
                except RuntimeError:
                    pass
            session.engine.step()
            session._publish()
            return session.snapshot()

    @app.post("/api/complete-phase/{instance_id}")
    async def complete_phase(instance_id: str) -> Dict[str, Any]:
        session: Session = app.state.session
        async with session._lock:
            try:
                session.engine.complete_phase(instance_id)
            except (KeyError, RuntimeError) as e:
                raise HTTPException(400, str(e))
            session._publish()
            return session.snapshot()

    @app.post("/api/reset")
    async def reset(req: ResetRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        await stop_auto(session)
        async with session._lock:
            session.reset(req.scenario)
            session._publish()
            return session.snapshot()

    @app.post("/api/scheduler")
    async def set_scheduler(req: SchedulerRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        session.set_scheduler(req.name)
        session._publish()
        return session.snapshot()

    @app.post("/api/auto")
    async def set_auto(req: AutoRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        if req.tick_ms is not None:
            session.tick_ms = max(20, int(req.tick_ms))
        if req.enabled and not session.auto:
            session.auto = True
            session._auto_task = asyncio.create_task(auto_loop(session))
        elif not req.enabled and session.auto:
            await stop_auto(session)
        session._publish()
        return session.snapshot()

    @app.post("/api/manual-resource")
    async def manual_resource(req: ManualResourceRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        async with session._lock:
            session.engine.set_manual_resource(req.resource_id, req.manual)
            session._publish()
            return session.snapshot()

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

    # ------------------------------------------------------------------ #
    # Static / SPA                                                       #
    # ------------------------------------------------------------------ #
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    return app
