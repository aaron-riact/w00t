"""Server smoke tests."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from petri.server import create_app


@pytest.fixture()
def app(tmp_path, monkeypatch):
    """A fresh ASGI app, with the layout dir redirected into a temp folder."""
    layout_dir = tmp_path / "layouts"
    monkeypatch.setattr("petri.server.LAYOUT_DIR", layout_dir)
    return create_app(scenario="machine_tending")


@pytest.fixture()
def client(app):
    """Sync TestClient for the bulk of read/write tests."""
    with TestClient(app) as c:
        yield c


# --------------------------------------------------------------------------- #
# Read API                                                                    #
# --------------------------------------------------------------------------- #

def test_state_returns_full_net(client):
    r = client.get("/api/state").json()
    assert r["scenario"] == "machine_tending"
    assert any(p["id"] == "raw" for p in r["net"]["places"])
    assert any(t["id"] == "pick" for t in r["net"]["transitions"])


def test_scenarios_lists_both(client):
    r = client.get("/api/scenarios").json()
    assert "machine_tending" in r and "wash_heavy" in r
    assert "description" in r["machine_tending"]


def test_history_endpoint(client):
    initial = client.get("/api/history/-1").json()
    assert len(initial["marking"]["raw"]) == 5
    assert [e["transition_id"] for e in initial["enabled"]] == ["pick"]
    client.post("/api/fire", json={"transition_id": "pick"})
    after = client.get("/api/history/0").json()
    assert len(after["marking"]["raw"]) == 4
    assert any(i["transition_id"] == "pick" for i in after["instances"])


# --------------------------------------------------------------------------- #
# Mutation API                                                                #
# --------------------------------------------------------------------------- #

def test_fire_then_step_completes_pick(client):
    r = client.post("/api/fire", json={"transition_id": "pick"}).json()
    inst_id = r["instance_id"]
    for _ in range(20):
        client.post("/api/step")
        state = client.get("/api/state").json()
        if any(i["id"] == inst_id and i["state"] == "done" for i in state["instances"]):
            return
    pytest.fail("pick never completed")


def test_step_is_unified_with_auto(client):
    """Step should also fire enabled transitions, not just tick.

    With nothing running, /api/step should fire `pick` (which is enabled)."""
    state = client.get("/api/state").json()
    assert state["event_count"] == 0
    client.post("/api/step")
    state2 = client.get("/api/state").json()
    assert state2["event_count"] >= 1     # at least transition_fired


def test_tick_advances_clock_without_firing(client):
    """/api/tick is a time-only verb: clock advances; scheduler stays silent.

    Even though `pick` is enabled at start, /api/tick must NOT fire it.
    This is what lets a user advance time (to satisfy a min_age dwell
    guard, or progress a running phase) without provoking unrelated
    transitions — the bug that motivated the tick/step split.
    """
    state = client.get("/api/state").json()
    assert state["event_count"] == 0
    assert state["tick"] == 0
    client.post("/api/tick")
    after = client.get("/api/state").json()
    assert after["tick"] == 1
    assert after["event_count"] == 0      # nothing fired


def test_pump_run_mode_ticks_without_scheduler(client):
    """`with_scheduler=False` runs a tick-only pump: time advances, no firing.

    We start a manual transition, then ask the pump to run in tick-only
    mode and verify the clock advances while the scheduler stays out of
    the way.
    """
    # Fire pick manually so we have a running instance whose phases
    # should still progress under tick-only mode.
    inst = client.post("/api/fire", json={"transition_id": "pick"}).json()
    started_events = client.get("/api/state").json()["event_count"]

    client.post("/api/auto", json={
        "enabled": True, "with_scheduler": False, "tick_ms": 20,
    })
    # Wait briefly for a few ticks to land.
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        s = client.get("/api/state").json()
        if s["tick"] >= 3:
            break
        time.sleep(0.02)
    client.post("/api/auto", json={"enabled": False})

    final = client.get("/api/state").json()
    assert final["tick"] >= 3
    # No NEW transitions were started by the pump (event count grew only
    # via phase_advanced / transition_completed for the pre-existing pick).
    new_fires = [
        e for e in client.get("/api/events").json()["events"]
        if e["type"] == "transition_fired" and e["seq"] >= started_events
    ]
    assert new_fires == []


def test_pump_run_mode_keeps_ticking_until_stopped(client):
    """Run is a shared clock, not a one-shot phase helper.

    Starting tick-only mode before any transition fires should keep the
    clock moving and should not invoke the scheduler. The user can then
    fire transitions manually and leave Run on to advance their phases.
    """
    client.post("/api/auto", json={
        "enabled": True, "with_scheduler": False, "tick_ms": 20,
    })
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        s = client.get("/api/state").json()
        if s["tick"] >= 3:
            break
        time.sleep(0.02)

    running = client.get("/api/state").json()
    assert running["running"] is True
    assert running["with_scheduler"] is False
    assert running["tick"] >= 3
    assert running["event_count"] == 0

    client.post("/api/auto", json={"enabled": False})
    stopped = client.get("/api/state").json()
    assert stopped["running"] is False


def test_scenario_switch_via_reset(client):
    client.post("/api/reset", json={"scenario": "wash_heavy"})
    r = client.get("/api/state").json()
    assert r["scenario"] == "wash_heavy"
    assert any(p["id"] == "washer_free" for p in r["net"]["places"])


def test_manual_resource_endpoint(client):
    client.post("/api/manual-resource",
                json={"resource_id": "CNC_A", "manual": True})
    r = client.get("/api/state").json()
    assert "CNC_A" in r["manual_resources"]
    client.post("/api/manual-resource",
                json={"resource_id": "CNC_A", "manual": False})
    r = client.get("/api/state").json()
    assert "CNC_A" not in r["manual_resources"]


# --------------------------------------------------------------------------- #
# Layout persistence                                                          #
# --------------------------------------------------------------------------- #

def test_layout_save_and_load_roundtrip(client, tmp_path, monkeypatch):
    layouts = {"raw": {"x": 999.0, "y": 100.0}}
    r = client.post("/api/layout", json={"layouts": layouts})
    assert r.status_code == 200
    got = client.get("/api/layout").json()
    assert got["layouts"]["raw"]["x"] == 999.0
    # Live engine reflects the new layout.
    state = client.get("/api/state").json()
    raw = next(p for p in state["net"]["places"] if p["id"] == "raw")
    assert raw["layout"]["x"] == 999.0


def test_layout_partial_save_does_not_clobber(client, tmp_path, monkeypatch):
    """Saving one node must not erase previously-saved positions for others."""
    client.post("/api/layout", json={"layouts": {"raw": {"x": 10.0, "y": 20.0}}})
    client.post("/api/layout", json={"layouts": {"output": {"x": 30.0, "y": 40.0}}})
    got = client.get("/api/layout").json()
    assert got["layouts"]["raw"]["x"] == 10.0
    assert got["layouts"]["output"]["x"] == 30.0


def test_layout_last_writer_wins(client, tmp_path, monkeypatch):
    """When the same node is dragged twice the later line replaces the earlier."""
    client.post("/api/layout", json={"layouts": {"raw": {"x": 1.0, "y": 2.0}}})
    client.post("/api/layout", json={"layouts": {"raw": {"x": 3.0, "y": 4.0}}})
    got = client.get("/api/layout").json()
    assert got["layouts"]["raw"]["x"] == 3.0
    assert got["layouts"]["raw"]["y"] == 4.0


# --------------------------------------------------------------------------- #
# SSE stream                                                                  #
# --------------------------------------------------------------------------- #

def test_sse_stream_yields_initial_snapshot(app):
    """SSE end-to-end via direct ASGI message driving — no sockets, no threads,
    no HTTP client. We act as the ASGI server: feed one HTTP request scope,
    collect outbound messages, and signal `http.disconnect` as soon as the
    first body frame arrives so the SSE generator unwinds cleanly.
    """
    async def drive() -> List[Dict[str, Any]]:
        rq: asyncio.Queue = asyncio.Queue()
        sent: List[Dict[str, Any]] = []
        first_body = asyncio.Event()

        async def receive() -> Dict[str, Any]:
            return await rq.get()

        async def send(msg: Dict[str, Any]) -> None:
            sent.append(msg)
            if msg["type"] == "http.response.body" and msg.get("body"):
                if not first_body.is_set():
                    first_body.set()
                    await rq.put({"type": "http.disconnect"})

        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/stream",
            "raw_path": b"/api/stream",
            "query_string": b"",
            "headers": [(b"host", b"asgi"), (b"accept", b"text/event-stream")],
            "server": ("asgi", 80),
            "client": ("asgi", 1234),
            "root_path": "",
        }
        await asyncio.wait_for(app(scope, receive, send), timeout=3.0)
        return sent

    messages = asyncio.run(drive())
    start = next(m for m in messages if m["type"] == "http.response.start")
    assert start["status"] == 200
    headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    assert headers["content-type"].startswith("text/event-stream")

    body = next(m["body"] for m in messages
                if m["type"] == "http.response.body" and m.get("body"))
    text = body.decode()
    assert text.startswith("event: state")
    payload = next(json.loads(line[len("data:"):].strip())
                   for line in text.splitlines() if line.startswith("data:"))
    assert payload["scenario"] == "machine_tending"
    assert any(p["id"] == "raw" for p in payload["net"]["places"])


# --------------------------------------------------------------------------- #
# Layout -> YAML                                                              #
# --------------------------------------------------------------------------- #

def test_save_layout_to_yaml(app, tmp_path, monkeypatch):
    """Save layout to YAML endpoint persists position changes to the .yaml."""
    from pathlib import Path
    from petri.scenarios import dump_scenario, load_scenario, list_scenarios

    real_scenarios = list_scenarios()
    scenario_id = "machine_tending"
    orig = real_scenarios[scenario_id]

    # Copy the scenario file into tmp_path so we don't mutate the real one.
    copy = tmp_path / f"{scenario_id}.yaml"
    copy.write_text(orig.read_text())

    fake_scenarios = {scenario_id: copy}
    monkeypatch.setattr(app.state.session.config, "scenarios", fake_scenarios)

    # Reset the engine with the fake path so the net references the copy.
    app.state.session.reset(scenario_id)

    with TestClient(app) as client:
        # Drag a node.
        client.post("/api/layout", json={"layouts": {"output": {"x": 999.0, "y": 888.0}}})
        resp = client.post("/api/layout/save-to-yaml")
        assert resp.status_code == 200

    # Reload from the copy — should have the new position.
    reloaded = load_scenario(copy)
    assert reloaded.places["output"].layout.x == 999.0
    assert reloaded.places["output"].layout.y == 888.0


def test_compress_layout(client, tmp_path, monkeypatch):
    """Compress layout history keeps only the last entry per node."""
    # Write two entries for the same node and one for another.
    layout_dir = tmp_path / "layouts"
    layout_dir.mkdir()
    log = layout_dir / "machine_tending.jsonl"
    log.write_text(
        '{"id": "raw", "x": 1.0, "y": 2.0}\n'
        '{"id": "output", "x": 3.0, "y": 4.0}\n'
        '{"id": "raw", "x": 5.0, "y": 6.0}\n'
    )

    monkeypatch.setattr("petri.server.LAYOUT_DIR", layout_dir)
    resp = client.post("/api/layout/compress")
    assert resp.status_code == 200

    got = client.get("/api/layout").json()
    assert got["layouts"]["raw"] == {"x": 5.0, "y": 6.0}
    assert got["layouts"]["output"] == {"x": 3.0, "y": 4.0}
