"""FastAPI app: serves the SPA + a thin REST API on top of the engine.

Single python command runs both backend and frontend:

    python -m petri          # default scenario, host=127.0.0.1, port=8000
    python -m petri --port 9000 --scenario machine_tending
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional
import asyncio
import importlib

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .engine import PetriEngine
from .scenarios import SCENARIOS
from .scheduler import FirstAvailable, RandomChoice, RoundRobin


STATIC_DIR = Path(__file__).parent / "static"


# --------------------------------------------------------------------------- #
# Session state                                                               #
# --------------------------------------------------------------------------- #

SCHEDULERS = {
    "first": FirstAvailable,
    "random": RandomChoice,
    "round_robin": RoundRobin,
}


class Session:
    """One running engine. The server holds exactly one session at a time;
    `reset` is the way to start over."""

    def __init__(self, scenario: str = "machine_tending") -> None:
        self.scenario = scenario
        self.engine = self._build_engine(scenario)
        self.scheduler_name = "round_robin"
        self.scheduler = SCHEDULERS[self.scheduler_name]()
        self.auto = False
        self.tick_ms = 250
        self._auto_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _build_engine(scenario: str) -> PetriEngine:
        if scenario not in SCENARIOS:
            raise HTTPException(404, f"unknown scenario: {scenario}")
        net = SCENARIOS[scenario].build()
        return PetriEngine(net)

    def reset(self, scenario: Optional[str] = None) -> None:
        self.scenario = scenario or self.scenario
        self.engine = self._build_engine(self.scenario)

    def set_scheduler(self, name: str) -> None:
        if name not in SCHEDULERS:
            raise HTTPException(400, f"unknown scheduler: {name}")
        self.scheduler_name = name
        self.scheduler = SCHEDULERS[name]()

    # ------------------------------------------------------------------- #
    # Snapshot for UI                                                      #
    # ------------------------------------------------------------------- #
    def snapshot(self) -> Dict[str, Any]:
        snap = self.engine.snapshot()
        snap["scenario"] = self.scenario
        snap["scheduler"] = self.scheduler_name
        snap["auto"] = self.auto
        snap["tick_ms"] = self.tick_ms
        return snap


# --------------------------------------------------------------------------- #
# Auto-run loop                                                                #
# --------------------------------------------------------------------------- #

async def _auto_loop(session: Session) -> None:
    try:
        while session.auto:
            async with session._lock:
                # Try to fire one transition.
                choice = session.scheduler.choose(session.engine.enabled_transitions())
                if choice is not None:
                    t, binding = choice
                    try:
                        session.engine.fire(t.id, [tok.id for tok in binding])
                    except RuntimeError:
                        pass
                # Always advance a tick to progress running phases.
                session.engine.step()
                # Stop automatically if nothing is enabled and nothing running.
                running = any(
                    i.state.value == "running"
                    for i in session.engine.instances.values()
                )
                if choice is None and not running:
                    session.auto = False
                    break
            await asyncio.sleep(session.tick_ms / 1000.0)
    except asyncio.CancelledError:
        pass


# --------------------------------------------------------------------------- #
# Request models                                                              #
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


# --------------------------------------------------------------------------- #
# App factory                                                                 #
# --------------------------------------------------------------------------- #

def create_app(scenario: str = "machine_tending") -> FastAPI:
    app = FastAPI(title="petri", version="0.1")
    session = Session(scenario=scenario)
    app.state.session = session

    # ------------------------------------------------------------------- #
    # API                                                                  #
    # ------------------------------------------------------------------- #
    @app.get("/api/scenarios")
    def list_scenarios():
        return {
            sid: {
                "id": sid,
                "name": getattr(mod, "NAME", sid),
                "description": getattr(mod, "DESCRIPTION", ""),
            }
            for sid, mod in SCENARIOS.items()
        }

    @app.get("/api/state")
    def get_state():
        return session.snapshot()

    @app.get("/api/events")
    def get_events():
        return {
            "events": session.engine.events.to_list(),
            "count": len(session.engine.events),
        }

    @app.get("/api/history/{seq}")
    def get_history(seq: int):
        try:
            return session.engine.history_frame(seq)
        except IndexError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/fire")
    async def fire(req: FireRequest):
        async with session._lock:
            try:
                inst = session.engine.fire(req.transition_id, req.token_ids)
            except (RuntimeError, KeyError) as e:
                raise HTTPException(400, str(e))
            return {"instance_id": inst.id, "state": session.snapshot()}

    @app.post("/api/step")
    async def step():
        async with session._lock:
            session.engine.step()
            return session.snapshot()

    @app.post("/api/complete/{instance_id}")
    async def complete(instance_id: str):
        async with session._lock:
            try:
                session.engine.complete_now(instance_id)
            except (KeyError, RuntimeError) as e:
                raise HTTPException(400, str(e))
            return session.snapshot()

    @app.post("/api/reset")
    async def reset(req: ResetRequest):
        await _stop_auto(session)
        session.reset(req.scenario)
        return session.snapshot()

    @app.post("/api/scheduler")
    async def set_scheduler(req: SchedulerRequest):
        session.set_scheduler(req.name)
        return session.snapshot()

    @app.post("/api/auto")
    async def set_auto(req: AutoRequest):
        if req.tick_ms is not None:
            session.tick_ms = max(20, int(req.tick_ms))
        if req.enabled and not session.auto:
            session.auto = True
            session._auto_task = asyncio.create_task(_auto_loop(session))
        elif not req.enabled and session.auto:
            await _stop_auto(session)
        return session.snapshot()

    # ------------------------------------------------------------------- #
    # Static / SPA                                                         #
    # ------------------------------------------------------------------- #
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/")
        def index():
            return FileResponse(STATIC_DIR / "index.html")

    return app


async def _stop_auto(session: Session) -> None:
    session.auto = False
    if session._auto_task is not None:
        session._auto_task.cancel()
        try:
            await session._auto_task
        except (asyncio.CancelledError, BaseException):
            pass
        session._auto_task = None
