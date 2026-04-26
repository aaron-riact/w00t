"""Smoke tests for the FastAPI app."""
from fastapi.testclient import TestClient

from petri.server import create_app


def _client():
    app = create_app(scenario="machine_tending")
    return TestClient(app)


def test_state_endpoint_returns_net():
    c = _client()
    r = c.get("/api/state")
    assert r.status_code == 200
    body = r.json()
    assert body["scenario"] == "machine_tending"
    assert any(p["id"] == "raw" for p in body["net"]["places"])
    assert any(t["id"] == "pick" for t in body["net"]["transitions"])


def test_fire_and_step():
    c = _client()
    # `pick` should be enabled at t=0 (raw stock + free robot).
    r = c.post("/api/fire", json={"transition_id": "pick"})
    assert r.status_code == 200, r.text
    inst_id = r.json()["instance_id"]
    # step a few times to complete pick (3 phases × 1 tick = 3)
    for _ in range(3):
        c.post("/api/step")
    state = c.get("/api/state").json()
    assert any(i["id"] == inst_id and i["state"] == "done" for i in state["instances"])


def test_history_endpoint():
    c = _client()
    c.post("/api/fire", json={"transition_id": "pick"})
    initial = c.get("/api/history/-1").json()
    after_fire = c.get("/api/history/0").json()
    # Initially raw has 5 parts; after firing pick one is consumed.
    assert len(initial["marking"]["raw"]) == 5
    assert len(after_fire["marking"]["raw"]) == 4


def test_scenarios_list():
    c = _client()
    r = c.get("/api/scenarios")
    assert "machine_tending" in r.json()


def test_reset():
    c = _client()
    c.post("/api/fire", json={"transition_id": "pick"})
    c.post("/api/reset", json={})
    state = c.get("/api/state").json()
    assert state["event_count"] == 0
    assert len(state["instances"]) == 0
