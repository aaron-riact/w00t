"""The runtime must stay transport-free.

`petri.runtime` is the layer both harnesses sit on: the FastAPI app and the
headless runner. If a web import creeps back into it the split has silently
undone itself, so assert the absence directly rather than trusting review.
"""
from __future__ import annotations

import ast
import asyncio
import io
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUNTIME = REPO / "petri" / "runtime.py"

WEB_PACKAGES = {"fastapi", "starlette", "sse_starlette", "pydantic", "uvicorn"}


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_runtime_imports_nothing_from_the_web_stack():
    assert not _imported_roots(RUNTIME) & WEB_PACKAGES


def test_runtime_is_importable_without_the_server():
    """Importing the runtime must not drag petri.server in behind it."""
    code = (
        "import sys, petri.runtime;"
        "assert 'petri.server' not in sys.modules;"
        "assert 'fastapi' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=REPO)


# --------------------------------------------------------------------------- #
# Headless harness                                                            #
# --------------------------------------------------------------------------- #

def _session(scenario: str, **kwargs):
    from petri.runtime import Session, SessionConfig
    from petri.scenarios import list_scenarios

    return Session(
        SessionConfig(scenarios=dict(list_scenarios()), initial_scenario=scenario),
        stand_in_duration=0.0, **kwargs,
    )


def test_headless_runs_a_scenario_to_idle():
    """The pump stops on its own when nothing is running and nothing is
    enabled — that is what makes a headless run terminate without a cap."""
    from petri import headless

    session = _session("machine_tending")
    raw = len(session.engine.net.places["raw"].tokens)
    out = io.StringIO()
    events = asyncio.run(headless.run(session, max_steps=500, out=out))

    assert events == len(session.engine.events)
    assert session.running is False
    assert session.pump_error is None
    assert not session.engine.enabled_transitions()
    # Every raw part made it through to the output bin.
    assert len(session.engine.net.places["output"].tokens) == raw
    assert not session.engine.net.places["raw"].tokens
    # Every recorded event reached the stream, in order.
    assert out.getvalue().count("\n") == events
    assert "transition_completed" in out.getvalue()


def test_headless_max_steps_stops_a_net_that_would_not_settle():
    from petri import headless

    session = _session("machine_tending", parts=5)
    asyncio.run(headless.run(session, max_steps=3, out=io.StringIO()))

    assert session.running is False
    assert session.engine.clock == 3


def test_headless_trace_matches_the_pump_it_ran():
    """Headless is not a second engine loop: the trace it prints is the
    session's own event log, so it cannot drift from an Auto run."""
    from petri import headless

    session = _session("machine_tending", parts=2)
    out = io.StringIO()
    asyncio.run(headless.run(session, max_steps=500, out=out))

    printed = [line for line in out.getvalue().splitlines() if line.strip()]
    logged = session.engine.events.to_list()
    assert [int(line.split()[0]) for line in printed] == [e["seq"] for e in logged]


def test_headless_summary_reports_the_resting_marking():
    from petri import headless

    session = _session("machine_tending")
    asyncio.run(headless.run(session, max_steps=500, out=io.StringIO()))
    pending = len(session.engine._pending_events)
    out = io.StringIO()
    headless.summarise(session, out=out)

    assert "phases from stand-ins" in out.getvalue()
    assert "output" in out.getvalue()
    # Reads the places directly: summarising must not drain the pending-event
    # buffer, which is what the SSE stream feeds on.
    assert len(session.engine._pending_events) == pending


@pytest.mark.parametrize("scenario", ["machine_tending", "torquestation_condensed"])
def test_headless_cli_exits_clean(scenario):
    """`python -m petri --headless` runs without a port and exits 0."""
    r = subprocess.run(
        [sys.executable, "-m", "petri", "--headless", "--parts", "1",
         "--scenario", scenario, "--steps", "500"],
        cwd=REPO, capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stderr
    assert "transition_completed" in r.stdout
    assert "8000" not in r.stdout          # no server was started
