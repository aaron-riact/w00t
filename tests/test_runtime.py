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


# --------------------------------------------------------------------------- #
# Command progress reaches subscribers                                        #
# --------------------------------------------------------------------------- #

async def _collect_progress(session, device_id, tick_ms=250):
    """Every command_progress value a subscriber sees for one device."""
    from petri.runtime import pump_loop

    session.tick_ms = tick_ms
    queue = session.subscribe()
    session.running = True
    session.with_scheduler = True
    pump = asyncio.create_task(pump_loop(session, max_steps=400))

    seen = []
    while not pump.done():
        try:
            snap = await asyncio.wait_for(queue.get(), timeout=5)
        except asyncio.TimeoutError:
            break
        for inst in snap.get("instances", []):
            if not inst.get("phase_command") or inst["state"] != "running":
                continue
            phase = inst["phases"][inst["phase_index"]]
            command = phase.get("command")
            if command and command["device"] == device_id:
                seen.append(round(inst.get("command_progress", 0.0), 2))
    await pump
    return seen


def _paced_world_session(scenario="torquestation_condensed"):
    """A session whose devices take long enough to publish progress."""
    from petri.runtime import Session, SessionConfig
    from petri.scenarios import list_scenarios, load_scenario
    from world import Part
    from world.factory import build_driver

    scenarios = dict(list_scenarios())
    net = load_scenario(scenarios[scenario])
    driver = build_driver(net.world_spec, parts=[Part("p1")])
    return Session(SessionConfig(scenarios=scenarios, initial_scenario=scenario),
                   phase_driver=driver, parts=1)


def test_device_progress_reaches_subscribers():
    """A device publishes progress several times per command, and every one
    of those must reach a client.

    Awaiting only the terminal result left the pump's own cadence as the only
    thing that took a snapshot, so the bar showed whichever value happened to
    be latched at an unrelated tick — 0% at every phase boundary, and never
    the intermediate steps in between.
    """
    session = _paced_world_session()
    seen = set(asyncio.run(_collect_progress(session, "arm")))

    # The world adapters publish in fifths; a subscriber sees each of them.
    assert {0.2, 0.4, 0.6, 0.8} <= seen


def test_a_command_is_seen_reaching_completion():
    """100% must be broadcast while the command still owns the phase.

    The device publishes it and finishes in the same breath, so unless the
    terminal value goes out before the phase advances, a client can only ever
    see a command jump from part-done to gone.
    """
    session = _paced_world_session()
    assert 1.0 in asyncio.run(_collect_progress(session, "arm"))


def test_publishing_is_skipped_when_nobody_is_listening():
    """Progress now publishes several times per command, and building a
    snapshot is the expensive part — a headless run has no one to build for."""
    session = _session("machine_tending")
    built = 0
    real = type(session).snapshot

    def counting(self):
        nonlocal built
        built += 1
        return real(self)

    type(session).snapshot = counting
    try:
        session._publish()
        assert built == 0
        session.subscribe()          # subscribe() takes its own snapshot
        built = 0
        session._publish()
        assert built == 1
    finally:
        type(session).snapshot = real


def test_a_state_read_does_not_steal_event_deltas_from_the_stream():
    """GET /api/state and a second subscriber's greeting both take a
    snapshot; neither must consume the deltas the SSE broadcast carries."""
    async def scenario():
        session = _session("machine_tending")
        queue = session.subscribe()
        queue.get_nowait()               # greeting

        async with session._lock:
            t, _ = session.engine.enabled_transitions()[0]
            session.fire(t.id)
            session.snapshot()           # the GET /api/state read
            session.subscribe().get_nowait()  # a second tab connecting
            session._publish()

        snap = queue.get_nowait()
        return [e["type"] for e in snap["events"]]

    assert "transition_fired" in asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Last-command latch                                                          #
# --------------------------------------------------------------------------- #

def _arm_of(session):
    return next(d for d in session.snapshot()["devices"] if d["id"] == "arm")


def test_last_command_latches_what_the_device_accepted():
    """The device's standing state is what we last commanded — it outlives the
    command, so the UI can show an arm's TCP while the arm sits idle."""
    from petri import headless

    session = _session("torquestation_condensed", parts=1)
    assert _arm_of(session)["last_command"] is None

    asyncio.run(headless.run(session, max_steps=500, out=io.StringIO()))

    arm = _arm_of(session)
    assert arm["last_command"]["name"] in {"moveL", "moveJ"}
    assert arm["last_command"]["args"]["tcp"]
    # Nothing is running any more; the latch survives anyway.
    assert not [i for i in session.snapshot()["instances"]
                if i["state"] == "running"]


def test_last_command_resolves_the_leased_device():
    """A `$gripper` TCP is latched as the device the lease named, not as the
    literal — the latch records what was issued, after Phase.bind."""
    from petri import headless

    session = _session("torquestation_condensed", parts=1)
    asyncio.run(headless.run(session, max_steps=500, out=io.StringIO()))

    tcps = {
        d["last_command"]["args"].get("tcp")
        for d in session.snapshot()["devices"]
        if d["last_command"] and "tcp" in d["last_command"]["args"]
    }
    assert tcps and not any(t.startswith("$") for t in tcps)
    assert tcps <= {"fork", "gripper1", "gripper2"}


def test_a_refused_command_does_not_latch():
    """A command the device rejects never moved anything, so it must not
    appear as that device's state."""
    from device.base import Command, Device, DeviceRegistry, PreconditionError
    from petri.runtime import DeviceMonitor

    class Refusing(Device):
        def __init__(self):
            super().__init__("arm", {"moveL"})

        def _do_issue(self, command):
            raise PreconditionError("nope")

    registry = DeviceRegistry()
    registry.register(Refusing())
    session = _session("torquestation_condensed", parts=1)
    monitor = DeviceMonitor(session, registry)

    with pytest.raises(PreconditionError):
        registry.get("arm").issue(Command("moveL", {"tcp": "fork"}))
    assert monitor.last_command("arm") is None


def test_a_command_refused_at_issue_fails_the_instance_and_never_latches():
    """A precondition refusal returns a FAILED handle without raising.
    dispatch must treat it like the raising path: fail the instance right
    there, and never latch the command as 'what the device accepted'."""
    from device.base import DeviceRegistry
    from device.world import ArmDevice
    from petri.builder import Flow, consume, emit
    from petri.engine import PetriEngine
    from petri.net import DeviceCommand, Phase
    from petri.runtime import DeviceMonitor
    from petri.tokens import Token
    from world import CNC, World

    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "mv",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("mv", command=DeviceCommand(
            "arm", "moveL", {"target": "nowhere"}))],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("mv")

    registry = DeviceRegistry()
    registry.register(ArmDevice(World(cnc=CNC())))

    class _EngineOnly:
        engine = eng

    monitor = DeviceMonitor(_EngineOnly(), registry)
    monitor.dispatch()

    assert inst.state.value == "failed"
    assert "unknown target" in inst.error
    assert monitor.last_command("arm") is None


def test_reset_forgets_the_previous_run_s_commands():
    from petri import headless

    session = _session("torquestation_condensed", parts=1)
    asyncio.run(headless.run(session, max_steps=500, out=io.StringIO()))
    assert _arm_of(session)["last_command"] is not None

    session.reset("torquestation_condensed")
    assert _arm_of(session)["last_command"] is None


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


def test_auto_does_not_retry_a_failed_command_every_tick(tmp_path):
    """A failed instance keeps its tokens, so the pump cannot fire the same
    transition again on them. Before, the tokens went straight back and Auto
    re-fired the failure on every tick — one more FAILED instance per tick,
    and the pump never went idle."""
    from device.base import DeviceRegistry
    from device.mock import MockDevice
    from petri.runtime import PhaseDriver, Session, SessionConfig, pump_loop

    scenario = tmp_path / "refuse.yaml"
    scenario.write_text(
        "devices: {arm: [moveL]}\n"
        "places: {a: {}, b: {}}\n"
        "transitions:\n"
        "  t:\n"
        "    consume: [{place: a, bind: x}]\n"
        "    produce: [{place: b, ref: x}]\n"
        "    phases: [{command: {device: arm, name: moveL}}]\n"
        "marking: {a: [{label: P1}]}\n"
    )

    class Refusing(PhaseDriver):
        def __init__(self):
            self.registry = DeviceRegistry()
            self.registry.register(MockDevice(
                "arm", {"moveL"}, duration=0.001, faults={"moveL": "collision"}))

    async def run():
        session = Session(SessionConfig({"refuse": scenario}, "refuse"),
                          phase_driver=Refusing())
        session.running = True
        session.tick_ms = 5
        await pump_loop(session, max_steps=100)
        return session

    session = asyncio.run(run())
    states = [i.state.value for i in session.engine.instances.values()]
    assert states == ["failed"]
    assert session.engine.clock < 100      # went idle, did not hit max_steps


# --------------------------------------------------------------------------- #
# Workflow: an opt-in safe-state filter over every firing                     #
# --------------------------------------------------------------------------- #

def _torquestation_session(**kwargs):
    from petri.runtime import Session, SessionConfig
    from petri.scenarios import list_scenarios

    return Session(SessionConfig(list_scenarios(), "torquestation_goals"),
                   goal_override=True, **kwargs)


def _v1_semi_v2_done(session):
    """Both vises in the CNC, V1 holding a semi and V2 a done part: cutting
    now would finish V1's part in V1."""
    from petri.tokens import ResourceToken, Token, pack

    def res(kind, rid, **data):
        return ResourceToken(resource_type=kind, resource_id=rid, data=data)

    marking = {
        "machine_v1": [pack({"vise": res("vise", "V1"),
                             "part": Token(kind="part", data={"state": "semi"})})],
        "machine_v2": [pack({"vise": res("vise", "V2"),
                             "part": Token(kind="part", data={"state": "done"})})],
        "gripper_free": [res("gripper", "G1", device="gripper1"),
                         res("gripper", "G2", device="gripper2")],
        "robot_free": [res("robot", "R1")],
    }
    for pid, place in session.engine.net.places.items():
        for tok in list(place.tokens):
            place.remove(tok)
        for tok in marking.get(pid, ()):
            place.add(tok)


def test_without_a_workflow_nothing_is_held():
    session = _torquestation_session()
    _v1_semi_v2_done(session)
    snap = session.snapshot()
    assert snap["workflow"] is None and snap["blocked"] == {}
    session.fire("do_machine")                 # the physics allows it


def test_a_workflow_holds_a_move_and_says_why():
    session = _torquestation_session(workflow="torquestation_routing")
    _v1_semi_v2_done(session)
    snap = session.snapshot()
    assert snap["workflow"] == "torquestation_routing"
    assert snap["blocked"] == {"do_machine": "would break never ?machine_v1.part.state=done"}
    assert "do_machine" not in {t.id for t, _ in session.allowed()}
    with pytest.raises(RuntimeError, match="is blocked: would break never"):
        session.fire("do_machine")
    session.fire("unload_V1")                  # what the workflow does allow


def test_a_workflow_applies_only_to_its_own_net():
    from petri.runtime import Session, SessionConfig
    from petri.scenarios import list_scenarios

    session = Session(SessionConfig(list_scenarios(), "machine_tending"),
                      workflow="torquestation_routing")
    assert session.safety is None
    assert session.snapshot()["workflow"] is None
    session.reset("torquestation_goals")
    assert session.safety is not None and session.safety.scenario == "torquestation_goals"


def test_an_unknown_workflow_fails_at_startup():
    with pytest.raises(ValueError, match="unknown workflow 'nope'"):
        _torquestation_session(workflow="nope")


def test_a_preferring_workflow_runs_the_cell_without_a_goal_table():
    """With the goal table lifted, round robin over the allowed moves
    shuffles forever. The workflow's preference delivers every part."""
    from petri.runtime import pump_loop

    async def run():
        session = _torquestation_session(workflow="torquestation_routing",
                                         stand_in_duration=0.0)
        session.running = True
        session.tick_ms = 1
        await pump_loop(session, max_steps=400)
        return session

    session = asyncio.run(run())
    assert len(session.engine.net.places["output"].tokens) == 4
    # Went idle once supply ran out, well before max_steps would stop it.
    assert session.engine.clock < 400


def test_an_active_goal_table_wins_over_the_workflows_preference():
    """Both answer which allowed move comes next; with the goal table on,
    the workflow only holds moves back and the goal table chooses."""
    from petri.runtime import pump_loop

    async def run():
        session = _torquestation_session(workflow="torquestation_routing",
                                         stand_in_duration=0.0)
        session.goal_override = False
        session.engine.set_goal_override(False)
        assert session.scheduled() == session.allowed()
        session.running = True
        session.tick_ms = 1
        await pump_loop(session, max_steps=400)
        return session

    session = asyncio.run(run())
    assert len(session.engine.net.places["output"].tokens) == 4


# --------------------------------------------------------------------------- #
# next: what the pump's next step fires, and which mechanism decided it       #
# --------------------------------------------------------------------------- #

def _fires_next(session):
    """Run one pump step; the transition it fired."""
    from petri.runtime import _step_once
    before = len(session.engine.events)
    _step_once(session)
    fired = [e for e in list(session.engine.events)[before:] if e.type == "transition_fired"]
    return fired[0].payload["transition_id"] if fired else None


def test_near_the_end_of_a_batch_next_is_its_fastest_finish():
    """Four parts: the batch plan steers, and next says how many are left."""
    from petri.runtime import Session, SessionConfig
    from petri.scenarios import list_scenarios

    session = Session(SessionConfig(list_scenarios(), "flip_cell"),
                      workflow="flip_cell_interlocks")
    nxt = session.snapshot()["next"]
    assert nxt["by"] == "plan"
    assert nxt["why"] == "the plan: the fastest finish, 4 parts left in the source"
    assert _fires_next(session) == nxt["transition"]


def test_far_from_the_end_next_is_the_steady_rhythm():
    """More parts than the batch horizon: the steady rhythm steers, until
    the end comes into range."""
    from petri.rhythm import BATCH_HORIZON
    from petri.runtime import Session, SessionConfig
    from petri.scenarios import list_scenarios

    session = Session(SessionConfig(list_scenarios(), "flip_cell"),
                      workflow="flip_cell_interlocks", parts=BATCH_HORIZON + 10)
    nxt = session.snapshot()["next"]
    assert nxt["by"] == "plan"
    assert nxt["why"] == f"the plan: the steady rhythm, {BATCH_HORIZON + 10} parts left in the source"
    assert _fires_next(session) == nxt["transition"]


def test_without_a_preference_next_is_the_schedulers_turn():
    """torquestation_goals with its goal table on: the goal table decides
    what is enabled, round robin picks — and next says both."""
    session = _torquestation_session()
    session.goal_override = False
    session.engine.set_goal_override(False)
    async def step():      # its device commands dispatch on the event loop
        return session.next_move(), _fires_next(session)

    nxt, fired = asyncio.run(step())
    assert nxt["by"] == "round_robin"
    assert "round robin's pick" in nxt["why"] and "the goal table (goal" in nxt["why"]
    assert fired == nxt["transition"]


def test_a_random_scheduler_can_only_name_the_candidates():
    session = _torquestation_session()
    session.set_scheduler("random")
    nxt = session.next_move()
    assert nxt["transition"] is None and nxt["among"]
    assert nxt["why"].startswith("random choice: any of")
