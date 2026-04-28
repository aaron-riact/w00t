"""Server smoke tests."""
from __future__ import annotations

import asyncio
import json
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
    client.post("/api/fire", json={"transition_id": "pick"})
    after = client.get("/api/history/0").json()
    assert len(after["marking"]["raw"]) == 4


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


def test_scenario_switch_via_reset(client):
    r = client.post("/api/reset", json={"scenario": "wash_heavy"}).json()
    assert r["scenario"] == "wash_heavy"
    assert any(p["id"] == "washer_free" for p in r["net"]["places"])


def test_manual_resource_endpoint(client):
    r = client.post("/api/manual-resource",
                    json={"resource_id": "CNC_A", "manual": True}).json()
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
