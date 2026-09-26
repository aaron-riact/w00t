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
    monkeypatch.setattr("petri.layout.LAYOUT_DIR", layout_dir)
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

_COMMAND_AFTER_GATE_YAML = """
name: dispatch_check
devices:
  mach: [run]
places:
  src: {{x: 0, y: 0}}
  dst: {{x: 100, y: 0}}
transitions:
  work:
    x: 50
    y: 0
    phases:
      - {first_phase}
      - {{command: {{device: mach, name: run}}}}
    consume:
      - {{place: src, bind: x}}
    produce:
      - {{place: dst, ref: x}}
marking:
  src:
    - {{label: P1}}
"""


def _dispatch_check_client(tmp_path, monkeypatch, first_phase):
    path = tmp_path / "dispatch_check.yaml"
    path.write_text(_COMMAND_AFTER_GATE_YAML.format(first_phase=first_phase))
    monkeypatch.setattr(
        "petri.server.list_scenarios", lambda: {"dispatch_check": path})
    return TestClient(create_app(scenario="dispatch_check"))


def _mach_last_command(client):
    state = client.get("/api/state").json()
    return next(d for d in state["devices"] if d["id"] == "mach")["last_command"]


def test_tick_dispatches_the_command_phase_it_advances_onto(
        tmp_path, monkeypatch):
    """With the pump off, a manual /api/tick that finishes a timed phase and
    lands on a command phase must issue the command — otherwise the instance
    stalls forever (command phases do not tick down)."""
    with _dispatch_check_client(
            tmp_path, monkeypatch, "{name: prep, duration: 1}") as client:
        client.post("/api/fire", json={"transition_id": "work"})
        assert _mach_last_command(client) is None
        client.post("/api/tick")     # prep done → command phase begins
        cmd = _mach_last_command(client)
        assert cmd is not None and cmd["name"] == "run"


def test_complete_phase_dispatches_the_command_phase_it_advances_onto(
        tmp_path, monkeypatch):
    """Same for the operator confirming a manual phase whose successor is a
    command phase."""
    with _dispatch_check_client(
            tmp_path, monkeypatch, "{name: confirm, manual: true}") as client:
        r = client.post("/api/fire", json={"transition_id": "work"}).json()
        assert _mach_last_command(client) is None
        client.post(f"/api/complete-phase/{r['instance_id']}")
        cmd = _mach_last_command(client)
        assert cmd is not None and cmd["name"] == "run"


def test_reset_bumps_the_generation_every_client_can_see(client):
    """Reset is shared state in a multi-user system. session_id survives a
    reset (same process), so the snapshot needs a generation id for other
    clients to notice their derived view just died."""
    before = client.get("/api/state").json()
    client.post("/api/reset", json={})
    after = client.get("/api/state").json()
    assert after["session_id"] == before["session_id"]
    assert after["generation"] == before["generation"] + 1


def test_fire_with_stale_token_ids_is_a_conflict_not_a_substitution(client):
    """token_ids whose tokens are gone (or never existed) must 409 — never
    silently fire whichever binding happens to be first."""
    before = client.get("/api/state").json()["event_count"]
    r = client.post("/api/fire", json={"transition_id": "pick",
                                       "token_ids": ["no-such-token"]})
    assert r.status_code == 409
    assert client.get("/api/state").json()["event_count"] == before


def test_fire_unknown_transition_is_404(client):
    r = client.post("/api/fire", json={"transition_id": "nonexistent"})
    assert r.status_code == 404


@pytest.mark.parametrize("verb", ["complete-phase", "return-tokens"])
def test_acting_on_a_finished_instance_says_so(client, verb):
    """A row's button can outlive its instance; the answer is a sentence,
    not the repr of a missing key."""
    r = client.post(f"/api/{verb}/no-such-instance")
    assert r.status_code == 404
    assert r.json()["detail"] == "that move is over — it has finished, or its tokens went back"


def test_fire_then_step_completes_pick(client):
    r = client.post("/api/fire", json={"transition_id": "pick"}).json()
    inst_id = r["instance_id"]
    for _ in range(20):
        client.post("/api/step")
        state = client.get("/api/state").json()
        # A done instance leaves the live set (failed ones linger).
        if all(i["id"] != inst_id for i in state["instances"]):
            return
    pytest.fail("pick never completed")


def test_step_names_the_move_it_started_or_none():
    """A step that only ticked says so, so the button can say why."""
    with TestClient(create_app(scenario="flip_cell", goal_override=True,
                               workflow="flip_cell_interlocks")) as c:
        assert c.post("/api/step").json()["fired"] == "pick"
        assert c.post("/api/step").json()["fired"] is None      # the plan waits for the pick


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
    with NullBackend under the hood.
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

    # Step until done (a done instance leaves the live set).
    for _ in range(30):
        client.post("/api/step")
        state = client.get("/api/state").json()
        if all(i["id"] != inst_id for i in state["instances"]):
            break
    else:
        pytest.fail("pick never completed")


def test_custom_phase_driver_enrich_snapshot(app):
    """enrich_snapshot adds extra keys to the state response."""
    from petri.server import NullBackend

    class EnrichDriver(NullBackend):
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
    from petri.server import create_app, NullBackend

    class TestDriver(NullBackend):
        def enrich_snapshot(self, snapshot):
            snapshot["custom"] = True
            return snapshot

    app = create_app(scenario="machine_tending", phase_driver=TestDriver())
    assert isinstance(app.state.session.phase_driver, TestDriver)

    with TestClient(app) as client:
        assert client.get("/api/state").json()["custom"] is True


def test_create_app_accepts_goal_override():
    """create_app's goal_override param starts the engine with gates lifted
    (this is the path the --no-goals CLI flag takes)."""
    app = create_app(scenario="torquestation_goals", goal_override=True)
    with TestClient(app) as client:
        r = client.get("/api/state").json()
        assert r["goal_override"] is True
        enabled = {e["transition_id"] for e in r["enabled"]}
        assert "load" in enabled


# --------------------------------------------------------------------------- #
# WorldPhaseDriver integration                                               #
# --------------------------------------------------------------------------- #

def _make_world_app(app, scenario_id="torquestation_goals"):
    """Swap the app's session to use WorldPhaseDriver with matching world.

    Defaults to the *unconverted* twin net: these tests drive the legacy
    world backend."""
    from world import CNC, Part, Vise, World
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
    # Zero durations: every transition now dispatches device commands, and
    # these tests drive the session synchronously — a command must therefore
    # finish at issue rather than after 0.3s of wall clock.
    app.state.session.phase_driver = WorldPhaseDriver(
        w, machine_duration=0, arm_duration=0, gripper_duration=0,
    )
    app.state.session.device_registry = app.state.session.phase_driver.registry
    app.state.session.device_monitor.registry = app.state.session.device_registry
    return w


def test_world_phase_driver_enrich_snapshot(app):
    """enrich_snapshot adds world state to the API response."""
    w = _make_world_app(app)
    with TestClient(app) as client:
        state = client.get("/api/state").json()
    assert "world" in state
    assert state["world"]["source_count"] == 4
    assert state["world"]["arm_position"] == "STATION"


def test_snapshot_reports_phase_source(app):
    """The snapshot names what sits behind the devices, so the UI can say
    whether commands are actuating anything."""
    assert app.state.session.phase_driver.source_name == "stand-ins"
    assert app.state.session.snapshot()["phases_from"] == "stand-ins"

    _make_world_app(app)
    assert app.state.session.phase_driver.source_name == "world model"
    assert app.state.session.snapshot()["phases_from"] == "world model"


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
            if all(i["id"] != inst_id for i in state["instances"]):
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


def test_a_net_declaring_no_commands_runs_its_timed_phases():
    """A net that declares no commands at all runs its plain timed phases
    unchanged — machine_tending has no `devices:` block, so resolution is
    pure pass-through."""
    from petri.scenarios import list_scenarios, load_scenario
    from world import CNC, Part, Vise, World
    net = load_scenario(list_scenarios()["machine_tending"])
    w = World(
        cnc=CNC(bay1=None, bay2=Vise("vB")),
        station=Vise("vA"),
        source=[Part(f"p{i+1}") for i in range(4)],
    )
    phases = [p.bind({}) for p in net.transitions["machine_A"].static_phases]
    assert [p.name for p in phases] == ["rough", "finish"]
    assert all(p.command is None for p in phases)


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
    """Each tick emits a world-state status line via the driver's log_state."""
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

def test_build_world_driver():
    """_build_world_phase_driver returns a WorldPhaseDriver for a net with
    a `world:` block."""
    from petri.__main__ import _build_world_phase_driver
    from world.server_driver import WorldPhaseDriver

    driver = _build_world_phase_driver("torquestation_condensed", None)
    assert isinstance(driver, WorldPhaseDriver)
    # Source count matches the scenario default (4).
    assert driver.world.source is not None
    assert len(driver.world.source) == 4


def test_build_world_driver_parts_override():
    """--parts=N overrides the source token count in both world and net."""
    from petri.__main__ import _build_world_phase_driver

    driver = _build_world_phase_driver("torquestation_condensed", 2)
    assert len(driver.world.source) == 2

    # Net source tokens also synced.
    src = driver.world.source
    assert src[0].id == "p1"
    assert src[1].id == "p2"


def test_cli_without_world_dispatches_to_stand_ins():
    """Without --world, create_app produces NullBackend — commands still
    dispatch, to stand-ins."""
    from petri.server import NullBackend, create_app

    app = create_app(scenario="torquestation_condensed")
    assert isinstance(app.state.session.phase_driver, NullBackend)


def test_cli_world_wires_the_world_driver(app):
    """create_app with a WorldPhaseDriver driver enriches the snapshot."""
    from petri.__main__ import _build_world_phase_driver

    driver = _build_world_phase_driver("torquestation_condensed", None)
    app2 = app.state.session.__class__(
        app.state.session.config,
        phase_driver=driver,
    )
    app2.reset("torquestation_condensed")
    snap = app2.snapshot()
    assert "world" in snap
    assert snap["world"]["source_count"] == 4


def test_scenario_switch_to_no_world_drops_world_driver():
    """Switching to a scenario without a world: block must drop the world
    driver (engine-only) instead of running the stale world model."""
    from petri.__main__ import _build_world_phase_driver
    from petri.server import NullBackend, create_app
    from world.server_driver import WorldPhaseDriver

    app = create_app(
        scenario="torquestation_condensed",
        phase_driver_factory=lambda sid: _build_world_phase_driver(sid, None,
        ),
    )
    assert isinstance(app.state.session.phase_driver, WorldPhaseDriver)

    with TestClient(app) as client:
        client.post("/api/reset", json={"scenario": "torquestation"})
        assert isinstance(app.state.session.phase_driver, NullBackend)
        # The dropped driver must not leak world state into the snapshot.
        snap = client.get("/api/state").json()
        assert "world" not in snap


def test_scenario_switch_back_to_world_rebuilds_driver():
    """Switching back to a world-model scenario rebuilds the world driver."""
    from petri.__main__ import _build_world_phase_driver
    from petri.server import NullBackend, create_app
    from world.server_driver import WorldPhaseDriver

    app = create_app(
        scenario="torquestation",
        phase_driver_factory=lambda sid: _build_world_phase_driver(sid, None,
        ),
    )
    assert isinstance(app.state.session.phase_driver, NullBackend)

    with TestClient(app) as client:
        client.post("/api/reset", json={"scenario": "torquestation_condensed"})
        assert isinstance(app.state.session.phase_driver, WorldPhaseDriver)
        snap = client.get("/api/state").json()
        assert snap["world"]["source_count"] == 4


def test_scenario_switch_to_no_world_runs_without_crash():
    """Full pump run on a no-world scenario after a world-driven start
    must not crash the pump with a stale world model."""
    from petri.__main__ import _build_world_phase_driver
    from petri.server import NullBackend, create_app

    app = create_app(
        scenario="torquestation_condensed",
        phase_driver_factory=lambda sid: _build_world_phase_driver(sid, None,
        ),
    )
    with TestClient(app) as client:
        client.post("/api/reset", json={"scenario": "machine_tending"})
        assert isinstance(app.state.session.phase_driver, NullBackend)
        client.post("/api/auto", json={"enabled": True, "with_scheduler": True})
        for _ in range(40):
            state = client.get("/api/state").json()
            if state.get("pump_error"):
                break
            if not state["running"]:
                break
        client.post("/api/auto", json={"enabled": False})
        state = client.get("/api/state").json()
        assert not state.get("pump_error"), state["pump_error"]


def test_scenario_switch_to_no_world_returns_note():
    """Switching to a scenario without a world: block reports the note so
    the UI can warn that --world is being ignored."""
    from petri.__main__ import _build_world_phase_driver
    from petri.server import create_app

    app = create_app(
        scenario="torquestation_condensed",
        phase_driver_factory=lambda sid: _build_world_phase_driver(sid, None,
        ),
    )
    with TestClient(app) as client:
        resp = client.post("/api/reset", json={"scenario": "torquestation"})
        assert resp.status_code == 200
        assert "note" in resp.json()
        assert "no world: block" in resp.json()["note"]


def test_reset_note_only_when_factory_drops_driver():
    """A plain engine-only app never reports a world note; a scenario that
    keeps the world driver reports none either."""
    from petri.__main__ import _build_world_phase_driver
    from petri.server import create_app

    plain = create_app(scenario="machine_tending")
    with TestClient(plain) as client:
        resp = client.post("/api/reset", json={"scenario": "torquestation"})
        assert "note" not in resp.json()

    app = create_app(
        scenario="machine_tending",
        phase_driver_factory=lambda sid: _build_world_phase_driver(sid, None,
        ),
    )
    with TestClient(app) as client:
        resp = client.post("/api/reset", json={"scenario": "torquestation_condensed"})
        assert "note" not in resp.json()


def test_snapshot_session_id_stable_within_process():
    """session_id identifies a backend generation: stable across scenario
    switches, distinct across freshly-created apps."""
    from petri.server import create_app

    app = create_app(scenario="machine_tending")
    with TestClient(app) as client:
        sid1 = client.get("/api/state").json()["session_id"]
        client.post("/api/reset", json={"scenario": "torquestation"})
        sid2 = client.get("/api/state").json()["session_id"]
        assert sid1 == sid2

    app2 = create_app(scenario="machine_tending")
    with TestClient(app2) as client:
        sid3 = client.get("/api/state").json()["session_id"]
    assert sid1 != sid3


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

    monkeypatch.setattr("petri.layout.LAYOUT_DIR", layout_dir)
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


# --------------------------------------------------------------------------- #
# Device-command phases (Increment 2)                                         #
# --------------------------------------------------------------------------- #

def test_world_driver_builds_device_registry():
    from world import CNC, Part, Vise, World
    from world.server_driver import WorldPhaseDriver

    w = World(cnc=CNC(bay1=None, bay2=Vise("vB")), station=Vise("vA"), source=[])
    driver = WorldPhaseDriver(w)
    reg = driver.registry
    assert sorted(d.id for d in reg.devices()) == ["arm", "gripper1", "gripper2", "machine"]
    assert reg.get("machine").supported_commands() == {"run", "door", "chuck"}


def test_session_provisions_world_driver_registry():
    """Session provisions the net's declared devices against the driver's
    registry — loudly, before anything moves."""
    from petri.scenarios import list_scenarios
    from petri.server import Session, SessionConfig
    from world import CNC, Part, Vise, World
    from world.server_driver import WorldPhaseDriver

    scenarios = dict(list_scenarios())
    config = SessionConfig(scenarios=scenarios, initial_scenario="torquestation_condensed")
    w = World(cnc=CNC(bay1=None, bay2=Vise("vB")), station=Vise("vA"), source=[Part("p1")])
    session = Session(config, phase_driver=WorldPhaseDriver(w))

    assert session.device_monitor is not None
    for device_id in ("machine", "arm", "gripper1", "gripper2"):
        assert session.device_registry.is_bound(device_id)
    # do_machine resolves through the session's driver to a command phase.
    t = session.engine.net.transitions["do_machine"]
    phases = [p.bind({}) for p in t.static_phases]
    assert phases[0].command is not None


def test_session_rejects_bad_input_without_http_exceptions():
    """A Session is driven headless as well as over HTTP, so its errors are
    plain Python exceptions — only the route knows what a status code is."""
    from petri.scenarios import list_scenarios
    from petri.server import Session, SessionConfig, UnknownScenario

    config = SessionConfig(scenarios=dict(list_scenarios()),
                           initial_scenario="machine_tending")
    session = Session(config)

    with pytest.raises(UnknownScenario):
        session.reset("no_such_scenario")
    with pytest.raises(ValueError):
        session.set_scheduler("no_such_scheduler")


def test_routes_still_translate_session_errors(client):
    """...and the routes keep translating them to the same status codes."""
    assert client.post("/api/reset", json={"scenario": "nope"}).status_code == 404
    assert client.post("/api/scheduler", json={"name": "nope"}).status_code == 400


def test_snapshot_lists_devices_with_provider():
    """The snapshot exposes provisioned devices (id, provider, bound,
    commands) so the UI can label simulated vs real adapters."""
    from petri.scenarios import list_scenarios
    from petri.server import Session, SessionConfig
    from world import CNC, Part, Vise, World
    from world.server_driver import WorldPhaseDriver

    scenarios = dict(list_scenarios())
    config = SessionConfig(scenarios=scenarios, initial_scenario="torquestation_condensed")
    w = World(cnc=CNC(bay1=None, bay2=Vise("vB")), station=Vise("vA"), source=[Part("p1")])
    session = Session(config, phase_driver=WorldPhaseDriver(w))

    devs = {d["id"]: d for d in session.snapshot()["devices"]}
    assert set(devs) == {"arm", "gripper1", "gripper2", "machine"}
    assert devs["machine"]["provider"] == "world model (simulated)"
    assert devs["machine"]["bound"] is True
    assert "run" in devs["machine"]["commands"]
    assert devs["gripper1"]["bound"] is True


def test_parts_override_syncs_engine_and_world():
    """`parts=` must reach both the engine's initial marking and the world
    model. A mismatch (engine keeps the YAML's 4 tokens while the world has
    N parts) crashes the run when the world runs out of raw stock."""
    import petri.__main__ as petri_main
    from petri.scenarios import list_scenarios
    from petri.server import Session, SessionConfig

    scenarios = dict(list_scenarios())
    config = SessionConfig(scenarios=scenarios, initial_scenario="torquestation_condensed")
    driver = petri_main._build_world_phase_driver("torquestation_condensed", 2)
    session = Session(config, phase_driver=driver, parts=2)

    assert len(session.phase_driver.world.source) == 2
    assert len(session.engine.net.places["source"].tokens) == 2
    # Override tokens stay raw stock, so `?place.part.state=raw` conditions hold.
    assert all(t.data["state"] == "raw" for t in session.engine.net.places["source"].tokens)

    session.reset()
    assert len(session.engine.net.places["source"].tokens) == 2
    assert len(session.phase_driver.world.source) == 2


def test_world_driver_machine_duration_knob():
    """The driver forwards a machine duration so a CLI flag can slow the
    (otherwise ~instant) machine.run command for a visible demo."""
    from world import CNC, Part, Vise, World
    from world.server_driver import WorldPhaseDriver

    w = World(cnc=CNC(bay1=None, bay2=Vise("vB")), station=Vise("vA"), source=[])
    assert WorldPhaseDriver(w).registry.get("machine")._duration == 0
    slow = WorldPhaseDriver(w, machine_duration=1.5)
    assert slow.registry.get("machine")._duration == 1.5


def test_world_driver_motion_duration_knobs():
    """Arm and gripper durations default to MOTION_DURATION and are
    individually overridable, so the pick chain's steps can be slowed."""
    from world import CNC, Part, Vise, World
    from world.factory import MOTION_DURATION
    from world.server_driver import WorldPhaseDriver

    w = World(cnc=CNC(bay1=None, bay2=Vise("vB")), station=Vise("vA"), source=[])
    reg = WorldPhaseDriver(w).registry
    assert reg.get("arm")._duration == MOTION_DURATION
    assert reg.get("gripper1")._duration == MOTION_DURATION
    slow = WorldPhaseDriver(w, arm_duration=0.8, gripper_duration=1.2)
    assert slow.registry.get("arm")._duration == 0.8
    assert slow.registry.get("gripper1")._duration == 1.2
    assert slow.registry.get("gripper2")._duration == 1.2
    assert slow.registry.get("machine")._duration == 0


def _minimal_command_net():
    from petri.net import (
        DeviceCommand, InputArc, OutputArc, PetriNet, Phase, Place, Ref, Transition,
    )
    from petri.tokens import Token

    net = PetriNet(name="mach")
    net.add_place(Place("a"))
    net.add_place(Place("b"))
    net.add_transition(Transition(
        "mach",
        consume=[InputArc("a", "x")],
        produce=[OutputArc("b", Ref("x"))],
        static_phases=(Phase("cut", 2, command=DeviceCommand("machine", "run")),),
    ))
    net.places["a"].add(Token(kind="part"))
    return net


class _FakeSession:
    """Stand-in for Session exposing just what DeviceMonitor touches."""

    def __init__(self, engine):
        self.engine = engine
        self._lock = asyncio.Lock()
        self.publishes = 0

    def _publish(self):
        self.publishes += 1


def test_device_monitor_issues_command_and_completes_phase():
    from device.base import DeviceRegistry
    from device.world import MachineDevice
    from petri.engine import PetriEngine
    from petri.server import DeviceMonitor
    from world import CNC, Part, PartState, Vise, World

    w = World(
        cnc=CNC(
            bay1=Vise("vA", Part("p1", PartState.RAW)),
            bay2=Vise("vB", Part("p2", PartState.SEMI)),
            chuck=True,
        ),
        station=Vise("vA"),
    )
    reg = DeviceRegistry()
    reg.register(MachineDevice(w))
    session = _FakeSession(PetriEngine(_minimal_command_net()))
    mon = DeviceMonitor(session, reg)

    async def run():
        session.engine.fire("mach")
        mon.dispatch()
        inst = session.engine.instances[list(session.engine.instances)[0]]
        for _ in range(100):
            await asyncio.sleep(0.02)
            if inst.state.value != "running":
                break
        return inst

    inst = asyncio.run(run())
    assert inst.state.value == "done"
    assert len(session.engine.net.places["b"].tokens) == 1
    # the command's world effect ran: parts advanced, machining stopped
    assert w.cnc.machining is False
    assert w.cnc.bay1.part.state is PartState.SEMI  # RAW -> SEMI
    assert w.cnc.bay2.part.state is PartState.DONE  # SEMI -> DONE
    assert session.publishes > 0


def test_device_monitor_fails_phase_when_command_refused():
    from device.base import DeviceRegistry
    from device.world import MachineDevice
    from petri.engine import PetriEngine
    from petri.server import DeviceMonitor
    from world import CNC, Part, Vise, World

    # Chuck released → run's precondition refuses the command.
    w = World(
        cnc=CNC(bay1=Vise("vA", Part("p1")), bay2=Vise("vB", Part("p2")), chuck=False),
        station=Vise("vA"),
    )
    reg = DeviceRegistry()
    reg.register(MachineDevice(w))
    session = _FakeSession(PetriEngine(_minimal_command_net()))
    mon = DeviceMonitor(session, reg)

    async def run():
        session.engine.fire("mach")
        mon.dispatch()
        inst = session.engine.instances[list(session.engine.instances)[0]]
        for _ in range(100):
            await asyncio.sleep(0.02)
            if inst.state.value != "running":
                break
        return inst

    inst = asyncio.run(run())
    assert inst.state.value == "failed"
    assert "chuck" in inst.error
    # The failed instance holds its token until the operator returns it.
    assert len(session.engine.net.places["a"].tokens) == 0
    session.engine.return_tokens(inst.id)
    assert len(session.engine.net.places["a"].tokens) == 1


MINIMAL_COMMAND_SCENARIO = """\
name: demo
devices:
  machine: [run]
places:
  a:        {label: "in",  x: 100, y: 100}
  b:        {label: "out", x: 300, y: 100}
transitions:
  do_machine:
    label: "machine"
    phases:
      - {command: {device: machine, name: run}}
    consume:
      - {place: a, bind: x}
    produce:
      - {place: b, ref: x}
"""


def test_session_device_monitor_runs_command_with_live_progress(tmp_path):
    """End-to-end: a Session with a world driver + registry runs do_machine
    as a machine.run device command, surfaces live progress in the snapshot,
    and completes the phase when the device finishes."""
    from device.base import DeviceRegistry
    from device.world import ArmDevice, GripperDevice, MachineDevice
    from petri.engine import InstanceState
    from petri.server import Session, SessionConfig
    from petri.tokens import Token
    from world import CNC, Part, Vise, World
    from world.server_driver import WorldPhaseDriver

    scenario = tmp_path / "demo.yaml"
    scenario.write_text(MINIMAL_COMMAND_SCENARIO)
    config = SessionConfig(scenarios={"demo": scenario}, initial_scenario="demo")

    w = World(
        cnc=CNC(
            bay1=Vise("vA", Part("p1")),
            bay2=Vise("vB", Part("p2")),
            chuck=True,
        ),
        station=Vise("vA"),
    )
    driver = WorldPhaseDriver(w)
    # Slower machine so the snapshot can catch intermediate progress.
    reg = DeviceRegistry()
    reg.register(MachineDevice(w, duration=0.3))
    reg.register(ArmDevice(w))
    reg.register(GripperDevice("gripper1", w))
    reg.register(GripperDevice("gripper2", w))
    driver.registry = reg
    session = Session(config, phase_driver=driver)

    t = session.engine.net.transitions["do_machine"]
    session.engine.net.places["a"].add(Token(kind="part"))
    tok = session.engine.net.places["a"].tokens[0]

    async def run():
        async with session._lock:
            inst = session.fire(t.id)
            session.device_monitor.dispatch()
        progress_seen = []
        for _ in range(300):
            await asyncio.sleep(0.01)
            snap = session.snapshot()
            i = next((x for x in snap["instances"] if x["id"] == inst.id), None)
            if i is None or i["state"] != "running":
                return inst, progress_seen
            if "command_progress" in i:
                progress_seen.append(i["command_progress"])
        raise RuntimeError("command phase never completed")

    inst, progress_seen = asyncio.run(run())
    assert inst.state.value == "done"
    assert inst.phases[inst.phase_index].command is not None
    assert len(progress_seen) > 0
    assert any(0.0 < p < 1.0 for p in progress_seen)  # live intermediate progress
    assert len(session.engine.net.places["b"].tokens) == 1
    assert w.cnc.machining is False


def test_session_device_monitor_drives_pick_chain(tmp_path):
    """End-to-end: pick resolves to moveL/grasp/moveL/grasp device commands
    that the DeviceMonitor issues in sequence, leaving the part in the
    station vise."""
    from device.base import Device, DeviceRegistry
    from petri.scenarios import list_scenarios
    from petri.server import Session, SessionConfig
    from world import CNC, Part, Vise, World
    from world.server_driver import WorldPhaseDriver

    class RecordingDevice(Device):
        def __init__(self, inner, log):
            super().__init__(inner.id, inner.supported_commands(), provider=inner.provider)
            self._inner = inner
            self._log = log

        def _do_issue(self, command):
            self._log.append((self.id, command.name, dict(command.args)))
            return self._inner._do_issue(command)

    scenarios = dict(list_scenarios())
    config = SessionConfig(scenarios=scenarios, initial_scenario="torquestation_condensed")

    w = World(
        cnc=CNC(bay1=None, bay2=Vise("vB")),
        station=Vise("vA"),
        source=[Part(f"p{i+1}") for i in range(4)],
    )
    driver = WorldPhaseDriver(w)
    log = []
    reg = DeviceRegistry()
    for dev in driver.registry.devices():
        reg.register(RecordingDevice(dev, log))
    driver.registry = reg
    session = Session(config, phase_driver=driver)

    # Pre-fire, the snapshot shows the commands the net declares. The gripper
    # is still `$gripper` because no lease has been taken yet — an honest
    # unknown, where the old projection guessed a canonical gripper1 and could
    # be contradicted by the gripper the net went on to allocate.
    snap = session.snapshot()
    pick = next(t for t in snap["net"]["transitions"] if t["id"] == "pick")
    assert [p["name"] for p in pick["phases"]] == [
        "arm.moveL", "$gripper.grasp", "arm.moveL", "$gripper.release",
    ]
    assert snap["phases_from"] == "world model"

    t = session.engine.net.transitions["pick"]
    bindings = session.engine.enabled_bindings(t)
    assert bindings, "pick should be enabled from the initial marking"
    consumed, _ = bindings[0]

    async def run():
        async with session._lock:
            inst = session.fire(t.id, [tok.id for tok in consumed])
            session.device_monitor.dispatch()
        # Well inside the first command's duration (arm.moveL is 0.3s): the
        # chain is mid-step, not applied all at once.
        await asyncio.sleep(0.1)
        mid = next(x for x in session.snapshot()["instances"] if x["id"] == inst.id)
        assert mid["state"] == "running"
        assert mid["phase_index"] == 0
        assert mid["phase_name"] == "arm.moveL"
        assert mid["command_progress"] is not None and mid["command_progress"] < 1.0
        assert w.arm.position.name == "STATION"  # first move still in flight
        for _ in range(300):
            await asyncio.sleep(0.01)
            snap = session.snapshot()
            i = next((x for x in snap["instances"] if x["id"] == inst.id), None)
            if i is None or i["state"] != "running":
                return inst
        raise RuntimeError("pick chain never completed")

    inst = asyncio.run(run())
    assert inst.state.value == "done"
    assert log == [
        # `tcp` resolved from the same lease as the grasping device, so the
        # move positions the tool point of the gripper that then actuates.
        ("arm", "moveL", {"target": "source", "tcp": "gripper1"}),
        ("gripper1", "grasp", {}),
        ("arm", "moveL", {"target": "station", "tcp": "gripper1"}),
        ("gripper1", "release", {}),
    ]
    assert w.station is not None and w.station.part is not None
    assert w.station.part.state.name == "RAW"
    assert len(w.source) == 3
    assert w.arm.position.name == "STATION"


def test_pump_crash_is_surfaced_not_silent(tmp_path, caplog):
    """A phase-driver exception must stop the pump and surface the traceback.

    Regression: an AssertionError in the world executor used to kill the
    pump task silently — auto stayed on, nothing moved, nothing logged.
    """
    from petri.scenarios import list_scenarios
    from petri.server import PhaseDriver, Session, SessionConfig, pump_loop

    class ExplodingDriver(PhaseDriver):
        def log_state(self, engine):
            raise AssertionError("boom: no vise at station")

    scenarios = dict(list_scenarios())
    config = SessionConfig(scenarios=scenarios, initial_scenario="machine_tending")
    session = Session(config, phase_driver=ExplodingDriver())
    session.with_scheduler = False

    session.running = True
    asyncio.run(pump_loop(session))

    assert session.running is False  # pump stopped, not spinning
    snap = session.snapshot()
    assert "AssertionError: boom: no vise at station" in snap["pump_error"]
    assert "Traceback" in snap["pump_error"]
    assert "boom: no vise at station" in caplog.text


def test_fire_binds_leased_device_into_the_instance_phases():
    """`$gripper` resolves from the lease the net allocated — the device id
    rides in the token's data, and fire() binds it into the instance's
    phases as part of resolving the binding. One derivation, one owner."""
    from petri.builder import Flow, consume, emit
    from petri.engine import PetriEngine as _Engine
    from petri.net import DeviceCommand, Phase
    from petri.tokens import ResourceToken, Token

    f = Flow()
    f.place("a"); f.place("b"); f.place("gripper_free")
    f.transition(
        "grab",
        consume=[consume("a", "x"), consume("gripper_free", "gripper")],
        produce=[emit("b", "x")],
        static_phases=[Phase("$gripper.grasp",
                             command=DeviceCommand("$gripper", "grasp"))],
    )
    f.net.places["a"].add(Token(kind="part"))
    f.net.places["gripper_free"].add(
        ResourceToken(resource_type="gripper", resource_id="G2",
                      data={"device": "gripper2"}))
    eng = _Engine(f.build())
    inst = eng.fire("grab")

    assert inst.phases[0].name == "gripper2.grasp"
    assert inst.phases[0].command.device_id == "gripper2"


# --------------------------------------------------------------------------- #
# One dispatch path — a configuration with no backend still has a registry    #
# --------------------------------------------------------------------------- #

def test_no_backend_still_provisions_stand_in_devices():
    """With no world driver the registry is filled from the net's declared
    requirements, so every configuration dispatches the same way. Stand-ins
    must say so — claiming the world-model provider would be a lie."""
    app = create_app(scenario="torquestation_condensed")
    with TestClient(app) as c:
        devices = {d["id"]: d for d in c.get("/api/state").json()["devices"]}

    assert set(devices) == {"machine", "arm", "gripper1", "gripper2"}
    assert all(d["bound"] for d in devices.values())
    assert devices["arm"]["provider"] == "stand-in (no backend)"
    assert sorted(devices["arm"]["commands"]) == ["moveJ", "moveL"]


def test_no_backend_runs_declared_command_phases_through_the_monitor():
    """The command phases actually dispatch and complete — no shim, no hang —
    and no world state moves, because nothing is behind the devices."""
    app = create_app(scenario="torquestation_condensed")
    with TestClient(app) as c:
        iid = c.post("/api/fire", json={"transition_id": "pick"}).json()["instance_id"]
        phases = None
        for _ in range(40):
            st = c.get("/api/state").json()
            inst = next((i for i in st["instances"] if i["id"] == iid), None)
            if inst is None:          # done instances leave the live set
                break
            assert inst["state"] == "running", f"failed at {inst['phase_name']}"
            phases = [p["name"] for p in inst["phases"]]
            time.sleep(0.05)
        else:
            pytest.fail(f"stalled at {inst['phase_name']}")

    assert phases == [
        "arm.moveL", "gripper1.grasp", "arm.moveL", "gripper1.release",
    ]
    assert "world" not in st          # no world model behind the stand-ins


def test_missing_device_fails_the_instance_instead_of_hanging():
    """A phase naming a device the net never declared is a loud failure at
    dispatch, not a silently stuck instance."""
    from petri.net import DeviceCommand, Phase

    app = create_app(scenario="torquestation_condensed")
    session = app.state.session
    t = session.engine.net.transitions["pick"]
    object.__setattr__(t, "static_phases",
                       (Phase("ghost.run", command=DeviceCommand("ghost", "run")),))

    with TestClient(app) as c:
        iid = c.post("/api/fire", json={"transition_id": "pick"}).json()["instance_id"]
        inst = next(i for i in c.get("/api/state").json()["instances"]
                    if i["id"] == iid)

    assert inst["state"] == "failed"
    assert "ghost" in inst["error"]


def test_return_tokens_endpoint_resolves_a_failed_instance():
    """The operator's verdict goes through one endpoint: the tokens go back
    and the instance leaves the live set. A second verdict is refused."""
    from petri.net import DeviceCommand, Phase

    app = create_app(scenario="torquestation_condensed")
    session = app.state.session
    t = session.engine.net.transitions["pick"]
    object.__setattr__(t, "static_phases",
                       (Phase("ghost.run", command=DeviceCommand("ghost", "run")),))

    with TestClient(app) as c:
        before = {p["id"]: len(p["tokens"])
                  for p in c.get("/api/state").json()["net"]["places"]}
        iid = c.post("/api/fire", json={"transition_id": "pick"}).json()["instance_id"]
        assert c.post(f"/api/return-tokens/{iid}").status_code == 200
        st = c.get("/api/state").json()
        assert [i for i in st["instances"] if i["id"] == iid] == []
        assert {p["id"]: len(p["tokens"]) for p in st["net"]["places"]} == before
        assert c.post(f"/api/return-tokens/{iid}").status_code == 404


def test_a_held_move_is_a_409_that_says_why():
    """Under --workflow the operator's fire goes through the same filter as
    the pump: refused loudly, with the reason, before anything moves."""
    from tests.test_runtime import _v1_semi_v2_done

    app = create_app(scenario="torquestation_goals", goal_override=True,
                     workflow="torquestation_routing")
    _v1_semi_v2_done(app.state.session)
    with TestClient(app) as c:
        st = c.get("/api/state").json()
        assert st["workflow"] == "torquestation_routing"
        assert "do_machine" in st["blocked"]
        r = c.post("/api/fire", json={"transition_id": "do_machine"})
        assert r.status_code == 409
        assert "would break never ?machine_v1.part.state=done" in r.text


def test_the_safety_report_is_served_with_frames_to_draw():
    app = create_app(scenario="torquestation_goals", workflow="torquestation_routing")
    with TestClient(app) as c:
        r = c.get("/api/safety")
        assert r.status_code == 200
        body = r.json()
        assert body["workflow"] == "torquestation_routing"
        assert body["blocked"] and all("marking" in e["example"] for e in body["blocked"])
    with TestClient(create_app(scenario="torquestation_goals")) as c:
        assert c.get("/api/safety").status_code == 404


def test_the_workflows_written_for_a_net_are_listed():
    with TestClient(create_app(scenario="torquestation_goals")) as c:
        assert c.get("/api/workflows").json() == {
            "scenario": "torquestation_goals", "workflows": ["torquestation_routing"]}
        assert c.get("/api/workflows?scenario=machine_tending").json()["workflows"] == []


def test_the_safety_report_carries_the_rhythm_when_throughput_is_preferred():
    app = create_app(scenario="torquestation_goals", workflow="torquestation_routing")
    with TestClient(app) as c:
        body = c.get("/api/safety").json()
        assert body["rhythm"] == {"parts": 1, "ticks": 37}
        assert body["batch"]["sections"]


def test_the_page_and_its_modules_are_revalidated_on_every_load():
    """A stale cached module beside a fresh app.js crashed the page after an
    upgrade; no-cache makes the browser check each file every load."""
    with TestClient(create_app()) as c:
        for path in ("/", "/static/app.js", "/static/activity-index.js"):
            r = c.get(path)
            assert r.status_code == 200, path
            assert r.headers["cache-control"] == "no-cache", path
        assert "cache-control" not in c.get("/api/state").headers


def test_step_fires_the_next_move_even_after_run_was_pressed():
    """Run sets the pump to tick without firing. Step read that same flag,
    so once Run had been pressed, Step only ever ticked the clock."""
    app = create_app(scenario="flip_cell", workflow="flip_cell_interlocks")
    with TestClient(app) as c:
        c.post("/api/auto", json={"enabled": True, "with_scheduler": False})   # Run
        c.post("/api/auto", json={"enabled": False})                           # stop
        nxt = c.get("/api/state").json()["next"]["transition"]
        before = c.get("/api/events").json()["count"]
        assert c.post("/api/step").status_code == 200
        events = c.get("/api/events").json()["events"][before:]
        fired = [e["payload"]["transition_id"] for e in events if e["type"] == "transition_fired"]
        assert fired == [nxt]
