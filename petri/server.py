"""FastAPI app — REST + Server-Sent Events over a `petri.runtime.Session`.

Single Python command runs both backend and SPA frontend:

    python -m petri                            # 127.0.0.1:8000
    python -m petri --port 9000 --scenario wash_heavy

This module is a harness: it owns the routes, the SSE fan-out and the static
mount, and nothing else. The engine, the device monitor and the pump live in
`petri.runtime`, which has no idea a web server exists. Names the tests and
the world package import from here are re-exported below.

Layout persistence: when the user edits node positions in the UI, the
positions for that scenario are saved to a hidden file
`./.petri-layout/{scenario}.jsonl` and loaded automatically next time.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from .layout import compress_layout, load_layout, save_layout
from .safety import workflows_for
from .scenarios import dump_scenario, list_scenarios, load_scenario
from .runtime import (
    PhaseDriver, Session, SessionConfig, UnknownScenario,
    _step_once, pump_loop, stop_pump,
)
# Re-exported for callers that still reach for these through the server.
from .runtime import DeviceMonitor, NullBackend, SCHEDULERS  # noqa: F401

STATIC_DIR = Path(__file__).parent / "static"
# A finished or resolved instance leaves the engine; a button still showing it is late.
_GONE = "that move is over — it has finished, or its tokens went back"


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
    workflow: Optional[str] = None,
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
        workflow=workflow,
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

    @app.get("/api/workflows")
    async def get_workflows(scenario: Optional[str] = None) -> Dict[str, Any]:
        """The workflows written for a scenario's net — what --workflow could
        name, so the UI can say a workflow exists when none is active."""
        sid = scenario or app.state.session.scenario_id
        return {"scenario": sid, "workflows": workflows_for(sid)}

    @app.get("/api/safety")
    async def get_safety() -> Dict[str, Any]:
        """The workflow's report — what each rule removes, which moves are
        refused — with an example frame for each, to draw on the canvas."""
        session: Session = app.state.session
        if session.safety is None:
            raise HTTPException(404, "no workflow applies to this scenario")
        rhythm = session.rhythm.summary() if session.rhythm is not None else None
        batch = (session.rhythm.batch_summary(session.batch_size)
                 if session.rhythm is not None and session.batch_size > 0 else None)
        return {"workflow": session.workflow, **session.safety.summary(),
                "rhythm": rhythm, "batch": batch}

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
                inst = session.fire(req.transition_id, req.token_ids)
            except KeyError:
                raise HTTPException(
                    404, f"unknown transition: {req.transition_id}")
            except (RuntimeError, ValueError) as e:
                # Not enabled, or the requested tokens are gone (consumed
                # under the client's feet) — a conflict, never a silent
                # fire of some other binding.
                raise HTTPException(409, str(e))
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
            session.engine.tick()
            session.phase_driver.log_state(session.engine)
            # A tick can finish a timed phase and land on a command phase;
            # the monitor's contract says dispatch after any such advance.
            session.device_monitor.dispatch()
            session._publish()
            return {"status": "accepted"}

    @app.post("/api/step")
    async def step() -> Dict[str, Any]:
        """Fire one scheduled transition AND tick once; `fired` names the
        move started, or is None when the step only ticked.

        This is exactly one iteration of the pump in `with_scheduler`
        mode — Step and Auto produce identical traces, so the manual
        button stays a faithful single-step of the simulation.
        """
        session: Session = app.state.session
        async with session._lock:
            fired = _step_once(session)
            session._publish()
            return {"status": "accepted", "fired": fired}

    @app.post("/api/complete-phase/{instance_id}")
    async def complete_phase(instance_id: str) -> Dict[str, Any]:
        session: Session = app.state.session
        async with session._lock:
            try:
                session.engine.complete_phase(instance_id)
            except KeyError:
                raise HTTPException(404, _GONE)
            except RuntimeError as e:
                raise HTTPException(400, str(e))
            # The confirmed phase's successor may be a command phase.
            session.device_monitor.dispatch()
            session._publish()
            return {"status": "accepted"}

    @app.post("/api/return-tokens/{instance_id}")
    async def return_tokens(instance_id: str) -> Dict[str, Any]:
        """The operator's verdict on a failed instance: the cell is as it
        was, so its consumed tokens go back where they came from."""
        session: Session = app.state.session
        async with session._lock:
            try:
                session.engine.return_tokens(instance_id)
            except KeyError:
                raise HTTPException(404, _GONE)
            except RuntimeError as e:
                raise HTTPException(400, str(e))
            session._publish()
            return {"status": "accepted"}

    @app.post("/api/reset")
    async def reset(req: ResetRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        await stop_pump(session)
        async with session._lock:
            try:
                note = session.reset(req.scenario)
            except UnknownScenario as e:
                raise HTTPException(404, str(e))
            session._publish()
            resp: Dict[str, Any] = {"status": "accepted"}
            if note:
                resp["note"] = note
            return resp

    @app.post("/api/scheduler")
    async def set_scheduler(req: SchedulerRequest) -> Dict[str, Any]:
        session: Session = app.state.session
        try:
            session.set_scheduler(req.name)
        except ValueError as e:
            raise HTTPException(400, str(e))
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
        # The page is ES modules importing each other. Left to heuristic
        # caching, a browser paired a fresh app.js with a stale module it
        # imports and crashed on the first render after every upgrade.
        # no-cache still caches, but revalidates each load (a 304 when
        # nothing changed), so the modules always come as one set.
        @app.middleware("http")
        async def revalidate_the_page(request: Request, call_next):
            response = await call_next(request)
            if request.url.path == "/" or request.url.path.startswith("/static/"):
                response.headers["Cache-Control"] = "no-cache"
            return response

        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    return app
