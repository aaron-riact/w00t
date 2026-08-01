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


# --------------------------------------------------------------------------- #
# PhaseDriver integration                                                    #
# --------------------------------------------------------------------------- #

def test_default_phase_driver_preserves_behaviour(client):
    """With no custom driver the server behaves exactly as before.

    Firing a transition, ticking, and stepping should all work normally
    with DefaultPhaseDriver under the hood.
    """
    state = client.get("/api/state").json()
    assert state["event_count"] == 0

    # Fire — should succeed, create an instance with phases.
    r = client.post("/api/fire", json={"transition_id": "pick"}).json()
    inst_id = r["instance_id"]
    state = client.get("/api/state").json()
    inst = next(i for i in state["instances"] if i["id"] == inst_id)
    assert inst["phase_count"] > 0

    # Tick — advances phase_index.
    client.post("/api/tick")
    state = client.get("/api/state").json()
    inst = next(i for i in state["instances"] if i["id"] == inst_id)
    assert inst["phase_index"] >= 1

    # Step until done.
    for _ in range(30):
        client.post("/api/step")
        state = client.get("/api/state").json()
        if any(i["id"] == inst_id and i["state"] == "done" for i in state["instances"]):
            break
    else:
        pytest.fail("pick never completed")


def test_custom_phase_driver_before_fire_called(app):
    """before_fire is called with the transition and consumed tokens."""
    from petri.server import PhaseDriver, DefaultPhaseDriver
    from petri.net import Phase, Transition
    from petri.tokens import Token

    calls: list = []

    class TrackingDriver(DefaultPhaseDriver):
        def before_fire(self, t, consumed):
            calls.append(("before_fire", t.id, [tok.id for tok in consumed]))
            return [Phase("work", duration=1)]

    app.state.session = app.state.session.__class__(
        app.state.session.config,
        phase_driver=TrackingDriver(),
    )

    with TestClient(app) as client:
        r = client.post("/api/fire", json={"transition_id": "pick"}).json()
        inst_id = r["instance_id"]

    assert len(calls) == 1
    assert calls[0][0] == "before_fire"
    assert calls[0][1] == "pick"


def test_custom_phase_driver_after_fire_called(app):
    """after_fire is called with the instance after engine.fire()."""
    from petri.server import PhaseDriver, DefaultPhaseDriver

    calls: list = []

    class TrackingDriver(DefaultPhaseDriver):
        def after_fire(self, inst):
            calls.append(("after_fire", inst.id, inst.state))

    app.state.session = app.state.session.__class__(
        app.state.session.config,
        phase_driver=TrackingDriver(),
    )

    with TestClient(app) as client:
        r = client.post("/api/fire", json={"transition_id": "pick"}).json()
        inst_id = r["instance_id"]

    assert len(calls) == 1
    assert calls[0][0] == "after_fire"
    assert calls[0][1] == inst_id


def test_custom_phase_driver_before_tick_called(app):
    """before_tick is called each time the engine ticks."""
    from petri.server import DefaultPhaseDriver

    call_count = 0

    class TrackingDriver(DefaultPhaseDriver):
        def before_tick(self, engine):
            nonlocal call_count
            call_count += 1

    app.state.session = app.state.session.__class__(
        app.state.session.config,
        phase_driver=TrackingDriver(),
    )

    with TestClient(app) as client:
        client.post("/api/tick")
        client.post("/api/tick")
        client.post("/api/tick")

    assert call_count == 3


def test_custom_phase_driver_enrich_snapshot(app):
    """enrich_snapshot adds extra keys to the state response."""
    from petri.server import DefaultPhaseDriver

    class EnrichDriver(DefaultPhaseDriver):
        def enrich_snapshot(self, snapshot):
            snapshot["world"] = {"phase": "day"}
            return snapshot

    app.state.session = app.state.session.__class__(
        app.state.session.config,
        phase_driver=EnrichDriver(),
    )

    with TestClient(app) as client:
        state = client.get("/api/state").json()
    assert state["world"] == {"phase": "day"}


def test_create_app_accepts_phase_driver():
    """create_app accepts and wires in a custom PhaseDriver."""
    from petri.server import create_app, DefaultPhaseDriver

    calls: list = []

    class TestDriver(DefaultPhaseDriver):
        def before_tick(self, engine):
            calls.append("tick")

    app = create_app(scenario="machine_tending", phase_driver=TestDriver())
    assert app.state.session.phase_driver is not None
    assert isinstance(app.state.session.phase_driver, TestDriver)

    with TestClient(app) as client:
        client.post("/api/tick")
    assert calls == ["tick"]


def test_create_app_accepts_goal_override():
    """create_app's goal_override param starts the engine with gates lifted
    (this is the path the --no-goals CLI flag takes)."""
    app = create_app(scenario="torquestation_goals", goal_override=True)
    with TestClient(app) as client:
        r = client.get("/api/state").json()
        assert r["goal_override"] is True
        enabled = {e["transition_id"] for e in r["enabled"]}
        assert "load" in enabled


def test_phase_resolved_persists_after_completion(app):
    """Resolved phases stay on the transition after the instance completes."""
    from petri.server import DefaultPhaseDriver
    from petri.net import Phase

    class ResolveDriver(DefaultPhaseDriver):
        def before_fire(self, t, consumed):
            return [Phase("short", duration=1)]

    app.state.session = app.state.session.__class__(
        app.state.session.config,
        phase_driver=ResolveDriver(),
    )

    pick = app.state.session.engine.net.transitions["pick"]
    orig_len = len(pick.phases)

    with TestClient(app) as client:
        r = client.post("/api/fire", json={"transition_id": "pick"}).json()
        inst_id = r["instance_id"]

    # Phases are now the resolved ones (shortened)
    assert len(pick.phases) < orig_len

    # Tick until done
    with TestClient(app) as client:
        for _ in range(30):
            client.post("/api/step")
            state = client.get("/api/state").json()
            if any(i["id"] == inst_id and i["state"] == "done" for i in state["instances"]):
                break
        else:
            pytest.fail("pick never completed")

    # Resolved phases persist — NOT restored to original
    assert len(pick.phases) < orig_len


def test_phase_resolved_persists_across_ticks(app):
    """Resolved phases survive tick cycles unchanged."""
    from petri.server import DefaultPhaseDriver
    from petri.net import Phase

    class ResolveDriver(DefaultPhaseDriver):
        def before_fire(self, t, consumed):
            return [Phase("short", duration=1)]

    app.state.session = app.state.session.__class__(
        app.state.session.config,
        phase_driver=ResolveDriver(),
    )

    pick = app.state.session.engine.net.transitions["pick"]
    orig_len = len(pick.phases)

    with TestClient(app) as client:
        client.post("/api/fire", json={"transition_id": "pick"})
        # Tick a bunch — no restore should happen
        for _ in range(10):
            client.post("/api/tick")

    assert len(pick.phases) < orig_len


# --------------------------------------------------------------------------- #
# WorldPhaseDriver integration                                               #
# --------------------------------------------------------------------------- #

def _make_world_app(app, scenario_id="torquestation_condensed"):
    """Swap the app's session to use WorldPhaseDriver with matching world."""
    from world import CNC, Part, Vise, World
    from world.petri_driver import ExecutorResolver
    from world.server_driver import WorldPhaseDriver

    app.state.session.reset(scenario_id)
    net = app.state.session.engine.net
    src = net.places["source"]
    n_parts = len(src.tokens) if src.tokens else 4
    raw = [Part(f"p{i+1}") for i in range(n_parts)]
    w = World(
        cnc=CNC(bay1=None, bay2=Vise("vB")),
        station=Vise("vA"),
        source=raw,
    )
    app.state.session.phase_driver = WorldPhaseDriver(w, resolver=ExecutorResolver())
    return w


def test_world_phase_driver_enrich_snapshot(app):
    """enrich_snapshot adds world state to the API response."""
    w = _make_world_app(app)
    with TestClient(app) as client:
        state = client.get("/api/state").json()
    assert "world" in state
    assert state["world"]["source_count"] == 4
    assert state["world"]["arm_position"] == "STATION"


def test_world_phase_driver_resolves_phases(app):
    """before_fire produces primitive-level phases, not YAML phases."""
    w = _make_world_app(app)
    pick = app.state.session.engine.net.transitions["pick"]
    orig_phase_count = len(pick.phases)

    with TestClient(app) as client:
        r = client.post("/api/fire", json={"transition_id": "pick"}).json()
        inst_id = r["instance_id"]
        state = client.get("/api/state").json()

    inst = next(i for i in state["instances"] if i["id"] == inst_id)
    assert inst["phase_count"] > orig_phase_count, (
        "expected more primitive-level phases than YAML phases"
    )


def test_world_phase_driver_executes_on_tick(app):
    """before_tick executes world primitives, changing world state."""
    w = _make_world_app(app)

    with TestClient(app) as client:
        client.post("/api/fire", json={"transition_id": "pick"})
        # No ticks yet — arm still at STATION
        assert w.arm.position.name == "STATION"

        # Tick once — first primitive (MoveTo SOURCE) executes.
        client.post("/api/tick")
        state = client.get("/api/state").json()
        assert w.arm.position.name == "SOURCE"
        assert state["world"]["arm_position"] == "SOURCE"

        # Tick again — PickSource executes: arm gets a part in gripper.
        client.post("/api/tick")
        assert w.arm.gripper1 is not None
        state = client.get("/api/state").json()
        assert state["world"]["gripper1"] is not None
        assert state["world"]["source_count"] == 3  # one consumed


def test_world_phase_driver_completes_cycle(app):
    """Fire pick and tick through all primitives until instance done."""
    w = _make_world_app(app)

    with TestClient(app) as client:
        r = client.post("/api/fire", json={"transition_id": "pick"}).json()
        inst_id = r["instance_id"]

        # Tick until done (4 primitives: MoveTo, PickSource, MoveTo, PlacePart)
        for _ in range(20):
            client.post("/api/tick")
            state = client.get("/api/state").json()
            if any(i["id"] == inst_id and i["state"] == "done" for i in state["instances"]):
                break
        else:
            pytest.fail("pick never completed")

    # Part should now be in the station vise
    assert w.station is not None
    assert w.station.part is not None
    assert w.station.part.state.name == "RAW"  # just picked from source
    assert w.arm.position.name == "STATION"    # final PlacePart moves to station
    # Source decremented
    assert len(w.source) == 3


@pytest.mark.parametrize("scenario_id", ["torquestation_goals", "torquestation_condensed"])
def test_executor_resolver_handles_unified_load(scenario_id):
    """The executor maps the unified `load` transition (goals/condensed) to
    a Shuttle — the same physical move as load_V1/load_V2 in the macro net."""
    from petri.scenarios import list_scenarios, load_scenario
    from world import CNC, Part, Vise, World
    from world.petri_driver import ExecutorResolver

    net = load_scenario(list_scenarios()[scenario_id])
    w = World(
        cnc=CNC(bay1=None, bay2=Vise("vB")),
        station=Vise("vA"),
        source=[Part(f"p{i+1}") for i in range(4)],
    )
    phases = ExecutorResolver().get_phases(net.transitions["load"], w, {})
    prims = [type(p.primitives[0]).__name__ for p in phases]
    assert prims == ["MoveTo", "PickVise", "MoveTo", "PlaceVise"]


def test_executor_resolver_falls_back_to_declared_phases():
    """Transitions not mapped in TRANSITION_CMD run their declared YAML
    phases unchanged — the executor must not KeyError on unmodeled
    transitions (e.g. machine_tending's machine_A/machine_B)."""
    from petri.scenarios import list_scenarios, load_scenario
    from world import CNC, Part, Vise, World
    from world.petri_driver import ExecutorResolver

    net = load_scenario(list_scenarios()["machine_tending"])
    w = World(
        cnc=CNC(bay1=None, bay2=Vise("vB")),
        station=Vise("vA"),
        source=[Part(f"p{i+1}") for i in range(4)],
    )
    phases = ExecutorResolver().get_phases(net.transitions["machine_A"], w, {})
    assert [p.name for p in phases] == ["rough", "finish"]
    assert all(p.primitives == () for p in phases)


def test_world_phase_driver_tick_does_not_fire(app):
    """/api/tick advances world primitives without firing new transitions."""
    w = _make_world_app(app)

    with TestClient(app) as client:
        client.post("/api/fire", json={"transition_id": "pick"})
        for _ in range(10):
            client.post("/api/tick")

    assert w.station is not None
    assert w.station.part is not None
    assert w.arm.position.name == "STATION"


def test_world_phase_driver_logs_on_tick(app, caplog):
    """before_tick emits a log line with world state after executing prims."""
    from world.server_driver import WorldPhaseDriver
    import logging

    w = _make_world_app(app)
    caplog.set_level(logging.INFO, logger="world.server_driver")

    with TestClient(app) as client:
        client.post("/api/fire", json={"transition_id": "pick"})
        client.post("/api/tick")

    assert len(caplog.records) >= 1
    record = caplog.records[-1]
    assert record.levelname == "INFO"
    assert "arm=" in record.getMessage()
    assert "src=" in record.getMessage()
    assert "g1=" in record.getMessage()


def test_world_phase_driver_reset_restores_world(app):
    """Reset after running transitions restores the world to initial state."""
    _make_world_app(app)

    with TestClient(app) as client:
        client.post("/api/fire", json={"transition_id": "pick"})
        for _ in range(20):
            client.post("/api/tick")

        state = client.get("/api/state").json()
        # World was mutated
        assert not (state["world"]["arm_position"] == "STATION"
                    and state["world"]["source_count"] == 4)

        client.post("/api/reset", json={})
        state = client.get("/api/state").json()

    # After reset, world should be fresh
    assert state["world"]["arm_position"] == "STATION"
    assert state["world"]["source_count"] == 4
    assert state["world"]["gripper1"] is None
    assert state["world"]["gripper2"] is None


# --------------------------------------------------------------------------- #
# CLI integration                                                              #
# --------------------------------------------------------------------------- #

def test_build_world_driver_executor():
    """_build_world_phase_driver with executor resolver returns WorldPhaseDriver."""
    from petri.__main__ import _build_world_phase_driver
    from world.server_driver import WorldPhaseDriver

    driver = _build_world_phase_driver("torquestation_condensed", "executor", None)
    assert isinstance(driver, WorldPhaseDriver)
    # Source count matches the scenario default (4).
    assert driver.world.source is not None
    assert len(driver.world.source) == 4


def test_build_world_driver_yaml():
    """_build_world_phase_driver with yaml resolver returns WorldPhaseDriver."""
    from petri.__main__ import _build_world_phase_driver
    from world.server_driver import WorldPhaseDriver

    driver = _build_world_phase_driver("torquestation_condensed", "yaml", None)
    assert isinstance(driver, WorldPhaseDriver)


def test_build_world_driver_parts_override():
    """--parts=N overrides the source token count in both world and net."""
    from petri.__main__ import _build_world_phase_driver

    driver = _build_world_phase_driver("torquestation_condensed", "executor", 2)
    assert len(driver.world.source) == 2

    # Net source tokens also synced.
    src = driver.world.source
    assert src[0].id == "p1"
    assert src[1].id == "p2"


def test_cli_no_resolver_defaults_engine_only():
    """Without --resolver, create_app produces DefaultPhaseDriver."""
    from petri.server import DefaultPhaseDriver, create_app

    app = create_app(scenario="torquestation_condensed")
    assert isinstance(app.state.session.phase_driver, DefaultPhaseDriver)


def test_cli_resolver_executor_wires_world(app):
    """create_app with a WorldPhaseDriver driver enriches the snapshot."""
    from petri.__main__ import _build_world_phase_driver

    driver = _build_world_phase_driver("torquestation_condensed", "executor", None)
    app2 = app.state.session.__class__(
        app.state.session.config,
        phase_driver=driver,
    )
    app2.reset("torquestation_condensed")
    snap = app2.snapshot()
    assert "world" in snap
    assert snap["world"]["source_count"] == 4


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


def test_goal_state_exposed_in_snapshot(client):
    """The latched goal and its override flag are part of the API state."""
    client.post("/api/reset", json={"scenario": "torquestation_goals"})
    r = client.get("/api/state").json()
    assert r["goal"] is not None
    assert r["goal_override"] is False


def test_goal_override_endpoint_lifts_gates(client):
    """POST /api/goal-override lifts @goal gates but keeps the goal latched."""
    client.post("/api/reset", json={"scenario": "torquestation_goals"})
    r = client.get("/api/state").json()
    assert r["goal"] == "FEED_V1"
    # `load` is physically possible (V1 at station, spindle free) but the
    # latched goal is FEED_V1, so its @goal LOAD_V1 gate blocks it.
    enabled = {e["transition_id"] for e in r["enabled"]}
    assert "load" not in enabled

    assert client.post(
        "/api/goal-override", json={"goal_override": True}
    ).json()["status"] == "accepted"

    r = client.get("/api/state").json()
    assert r["goal_override"] is True
    # The decision table is still consulted — the gate is off, the goal is not.
    assert r["goal"] == "FEED_V1"
    enabled = {e["transition_id"] for e in r["enabled"]}
    assert "load" in enabled

    client.post("/api/goal-override", json={"goal_override": False})
    r = client.get("/api/state").json()
    assert r["goal_override"] is False
    enabled = {e["transition_id"] for e in r["enabled"]}
    assert "load" not in enabled


def test_goal_override_persists_across_reset(client):
    """The override is session state: it survives a scenario reset."""
    client.post("/api/reset", json={"scenario": "torquestation_goals"})
    client.post("/api/goal-override", json={"goal_override": True})
    client.post("/api/reset", json={"scenario": "torquestation_goals"})
    r = client.get("/api/state").json()
    assert r["goal_override"] is True
    enabled = {e["transition_id"] for e in r["enabled"]}
    assert "load" in enabled
