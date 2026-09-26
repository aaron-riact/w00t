"""Safe-state deadlock avoidance on the torquestation cell (prototype)."""
from __future__ import annotations

import random
from dataclasses import replace

import pytest

from petri.engine import PetriEngine
from petri.net import Phase
from petri.safety import SafeSet
from petri.scenarios import list_scenarios, load_scenario, override_source_parts
from petri.scheduler import RandomChoice
from petri.tokens import ResourceToken, Token, pack

TORQUESTATION = list_scenarios()["torquestation_goals"]


@pytest.fixture(scope="module")
def safe() -> SafeSet:
    return SafeSet(TORQUESTATION)


def _run(safe: SafeSet, seed: int, *, filtered: bool, steps: int = 300,
         prefer: bool = False, scheduler=None) -> PetriEngine:
    """Random choice over the physical envelope (goal table lifted), each
    phase a random 1-3 ticks so firings overlap as they do on the cell."""
    net = load_scenario(TORQUESTATION)
    override_source_parts(net, 300)
    rng = random.Random(seed)
    net = replace(net, transitions={
        tid: replace(t, static_phases=tuple(
            Phase(p.name, rng.randint(1, 3)) for p in t.static_phases))
        for tid, t in net.transitions.items()
    })
    engine = PetriEngine(net)
    engine.set_goal_override(True)
    scheduler = scheduler or RandomChoice(seed)
    for _ in range(steps):
        enabled = engine.enabled_transitions()
        if filtered:
            enabled = safe.filter(engine, enabled)
        if prefer:
            enabled = safe.fewest_moves(engine, enabled)
        choice = scheduler.choose(enabled)
        if choice is not None:
            engine.fire(choice[0].id, [tok.id for tok in choice[1]])
        engine.tick()
    return engine


def _in(key, place):
    return next(toks for pid, toks in key if pid == place)


def test_the_start_is_safe_and_every_doomed_state_is_the_gripper_deadlock(safe) -> None:
    """Exhaustive search finds one way to doom the cell: both grippers hold
    semi parts while V2 holds a part. A semi goes only into an empty V2;
    emptying V2 takes a free gripper; there is none. The cell still moves —
    vises shuttle — but it can never deliver again."""
    assert safe.start in safe.safe
    doomed = [k for k in safe.moves if k not in safe.safe]
    assert doomed
    for key in doomed:
        held = _in(key, "holding")
        assert len(held) == 2
        assert all("'semi'" in repr(tok) for tok in held)
        v2 = [tok for place in ("station", "machine_v2") for tok in _in(key, place)
              if "V2" in repr(tok)]
        assert v2 and all(len(tok[3]) == 2 for tok in v2)  # V2 holds a part


@pytest.mark.parametrize("seed", [9, 18])
def test_without_the_filter_random_choice_can_doom_the_cell(safe, seed) -> None:
    assert not safe.is_safe(_run(safe, seed, filtered=False))


@pytest.mark.parametrize("seed", [9, 18, 0, 1])
def test_with_the_filter_the_cell_stays_safe_and_keeps_delivering(safe, seed) -> None:
    engine = _run(safe, seed, filtered=True)
    assert safe.is_safe(engine)
    assert engine.net.places["output"].tokens


def test_a_net_with_dwell_guards_is_refused() -> None:
    """Token age is forgotten, so a min_age guard cannot be modelled."""
    with pytest.raises(ValueError, match="min_age"):
        SafeSet(list_scenarios()["wash_heavy"])


# --------------------------------------------------------------------------- #
# never rules: trim what the physics allows down to what is wanted            #
# --------------------------------------------------------------------------- #

ROUTING = [
    "?machine_v1.part.state=done",                   # op2 belongs to V2
    "?station.vise=V1, ?station.part.state=done",
    "?station.vise=V2, ?station.part.state=raw",     # raw stock goes into V1
    "?machine_v2.part.state=raw",
]


@pytest.fixture(scope="module")
def routed() -> SafeSet:
    return SafeSet(TORQUESTATION, never=ROUTING)


def test_routing_rules_trim_the_physics_and_the_cell_still_produces(routed) -> None:
    assert routed.start in routed.safe
    assert routed.broken
    assert not any(k in routed.safe for k in routed.broken)
    assert "the start can keep producing" in routed.report()


def test_the_report_names_states_doomed_only_by_the_rules(routed) -> None:
    """Under the routing rules a third semi part strands the cell: V2's semi
    needs machining, which would finish V1's semi in V1 — forbidden — so V1
    must be emptied first, into the last free gripper: the gripper deadlock.
    The physics alone could still finish that part in V1."""
    stranded = [k for k in routed.moves if k not in routed.broken
                and k in routed.physics_safe and k not in routed.safe]
    assert stranded
    for key in stranded:
        semis = sum(repr(toks).count("'semi'") for _, toks in key)
        assert semis == 3
    assert f"{len(stranded)} of them doomed only by the rules" in routed.report()


def test_with_rules_the_filter_keeps_the_cell_inside_them(routed) -> None:
    engine = _run(routed, 9, filtered=True)
    assert routed.is_safe(engine)
    assert engine.net.places["output"].tokens


def test_a_rule_that_blocks_delivery_is_reported_not_hidden() -> None:
    s = SafeSet(TORQUESTATION, never=["holding"])   # no part may be held
    assert s.start not in s.safe
    assert "CANNOT KEEP PRODUCING" in s.report()


def test_a_rule_the_start_breaks_is_a_setup_error() -> None:
    with pytest.raises(ValueError, match="start state breaks"):
        SafeSet(TORQUESTATION, never=["?station.vise=V1"])


def test_a_rule_naming_nothing_real_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown place 'staton'"):
        SafeSet(TORQUESTATION, never=["?staton.vise"])


# --------------------------------------------------------------------------- #
# Workflow files: rules kept apart from the nets they trim                    #
# --------------------------------------------------------------------------- #

def test_every_shipped_workflow_loads_and_can_keep_producing() -> None:
    from petri.safety import list_workflows, load_workflow

    for name, path in list_workflows().items():
        safe = load_workflow(path)
        assert safe.start in safe.safe, name


def test_the_routing_workflow_is_the_routing_rules(routed) -> None:
    from petri.safety import list_workflows, load_workflow

    safe = load_workflow(list_workflows()["torquestation_routing"])
    assert safe.never == ROUTING
    assert safe.report() == routed.report()


def test_a_workflow_with_an_unknown_key_is_refused(tmp_path) -> None:
    from petri.safety import load_workflow

    path = tmp_path / "w.yaml"
    path.write_text("net: torquestation_goals\nnevr: ['holding']\n")
    with pytest.raises(ValueError, match="unknown keys \\['nevr'\\]"):
        load_workflow(path)


def test_the_command_prints_the_report(capsys) -> None:
    from petri.safety import main

    main(["torquestation_routing"])
    out = capsys.readouterr().out
    assert "306 states the physics allows" in out
    assert "the start can keep producing" in out


# --------------------------------------------------------------------------- #
# What the workflow blocks, said so an author can check it                    #
# --------------------------------------------------------------------------- #

def test_describe_names_what_sits_where(safe) -> None:
    assert safe.describe(safe.start) == (
        "gripper_free G1 G2 · machine_v2 V2 · robot_free R1 · station V1")


def test_describe_shows_every_attribute_of_a_part_state_first() -> None:
    from petri.safety import _describe, _shape

    assert _describe(_shape(Token(kind="part", data={"label": "P1", "state": "op1", "face": "B"}))) == "op1/B"
    assert _describe(_shape(Token(kind="part", data={"label": "P1", "state": "raw"}))) == "raw"
    assert _describe(_shape(Token(kind="offcut", data={}))) == "offcut"


def test_the_physics_alone_refuses_only_the_last_gripper_while_v2_is_full(safe) -> None:
    """The one doomed situation has one way in: pick_part lifting V1's semi
    into the last free gripper while the other holds a semi and V2 a part."""
    refused = safe.blocked()
    assert list(refused) == [("pick_part", "dooms the cell")]
    for key in refused[("pick_part", "dooms the cell")]:
        line = safe.describe(key)
        assert "holding G1[semi]" in line or "holding G2[semi]" in line
        assert "station V1[semi]" in line
        assert "V2[" in line


def test_the_routing_rules_refuse_the_moves_that_break_them(routed) -> None:
    refused = routed.blocked()
    assert ("do_machine", "breaks never ?machine_v1.part.state=done") in refused
    assert ("pick", "breaks never ?station.vise=V2, ?station.part.state=raw") in refused
    assert ("pick_part", "dooms the cell") in refused
    report = routed.report()
    assert "moves the workflow blocks:" in report
    assert "do_machine  breaks never ?machine_v1.part.state=done  (in 16 states), e.g." in report



def _engine_at(marking) -> PetriEngine:
    """A torquestation engine whose marking is exactly *marking*."""
    net = load_scenario(TORQUESTATION)
    for pid, place in net.places.items():
        for tok in list(place.tokens):
            place.remove(tok)
        for tok in marking.get(pid, ()):
            place.add(tok)
    engine = PetriEngine(net)
    engine.set_goal_override(True)
    return engine


def _part(state):
    return Token(kind="part", data={"state": state})


def _res(kind, rid, **data):
    return ResourceToken(resource_type=kind, resource_id=rid, data=data)


def test_verdict_says_why_a_move_is_refused(safe, routed) -> None:
    station = pack({"vise": _res("vise", "V1"), "part": _part("semi")})
    robot = _res("robot", "R1")
    g1 = _res("gripper", "G1", device="gripper1")
    engine = _engine_at({
        "station": [station],
        "machine_v2": [pack({"vise": _res("vise", "V2"), "part": _part("done")})],
        "holding": [pack({"gripper": _res("gripper", "G2", device="gripper2"),
                          "part": _part("semi")})],
        "gripper_free": [g1],
        "robot_free": [robot],
    })
    # Lifting V1's semi into the last free gripper: the gripper deadlock.
    why = safe.verdict(engine, "pick_part", [station.id, robot.id, g1.id])
    assert why.startswith("would doom the cell: ")
    assert "holding G1[semi] G2[semi]" in why
    # Putting V1 back in the CNC instead keeps the cell able to produce.
    assert safe.verdict(engine, "load", [station.id, robot.id]) is None


def test_verdict_names_the_rule_a_move_would_break(routed) -> None:
    v1 = pack({"vise": _res("vise", "V1"), "part": _part("semi")})
    v2 = pack({"vise": _res("vise", "V2"), "part": _part("done")})
    engine = _engine_at({
        "machine_v1": [v1], "machine_v2": [v2],
        "gripper_free": [_res("gripper", "G1", device="gripper1"),
                         _res("gripper", "G2", device="gripper2")],
        "robot_free": [_res("robot", "R1")],
    })
    assert routed.verdict(engine, "do_machine", [v1.id, v2.id]) == (
        "would break never ?machine_v1.part.state=done")


# --------------------------------------------------------------------------- #
# progress: the simplest preference — the next delivery, in the fewest moves  #
# --------------------------------------------------------------------------- #

def test_every_safe_state_knows_its_moves_to_the_next_delivery(routed) -> None:
    assert set(routed.safe) <= set(routed.to_delivery)
    assert not set(routed.to_delivery) - set(routed.safe)
    assert routed.to_delivery[routed.start] == 13


def test_safety_alone_lets_round_robin_shuffle_forever(routed) -> None:
    """Every state it passes through is safe — the cell could produce — so
    the filter has nothing to refuse, and round robin never delivers."""
    from petri.scheduler import RoundRobin

    engine = _run(routed, 0, filtered=True, scheduler=RoundRobin())
    assert routed.is_safe(engine)
    assert engine.net.places["output"].tokens == []


@pytest.mark.parametrize("seed", [0, 9])
def test_progress_delivers_without_a_goal_table(routed, seed) -> None:
    """Keeping only moves on a shortest path to the next delivery rules the
    shuffle out: on the same timed cell it delivers 4-6 parts in 300 ticks,
    where the hand-written goal table delivers 5-7."""
    from petri.scheduler import RoundRobin

    engine = _run(routed, seed, filtered=True, prefer=True, scheduler=RoundRobin())
    assert routed.is_safe(engine)
    assert len(engine.net.places["output"].tokens) >= 4


def test_a_workflow_names_its_preference() -> None:
    from petri.safety import list_workflows, load_workflow

    assert load_workflow(list_workflows()["torquestation_routing"]).prefer == "throughput"
    with pytest.raises(ValueError, match="unknown preference 'fastest'"):
        SafeSet(TORQUESTATION, prefer="fastest")
    with pytest.raises(ValueError, match="throughput needs durations"):
        SafeSet(TORQUESTATION, prefer="throughput")


# --------------------------------------------------------------------------- #
# Examples an author can look at                                              #
# --------------------------------------------------------------------------- #

def test_a_state_is_drawn_as_a_history_frame(safe) -> None:
    frame = safe.frame(safe.start)
    assert set(frame) >= {"tick", "marking", "enabled", "instances"}
    assert [t["parts"]["vise"]["resource_id"] for t in frame["marking"]["station"]] == ["V1"]
    assert all("age" in t for toks in frame["marking"].values() for t in toks)
    assert {e["transition_id"] for e in frame["enabled"]} >= {"load", "pick"}
    assert frame["description"] == safe.describe(safe.start)


def test_the_summary_carries_the_report_with_examples_to_draw(routed) -> None:
    summary = routed.summary()
    assert summary["scenario"] == "torquestation_goals"
    assert [r["rule"] for r in summary["rules"]] == ROUTING
    assert [r["removes"] for r in summary["rules"]] == [46, 23, 23, 46]
    assert summary["stranded"] == 6 and summary["start_can_produce"]
    for entry in summary["blocked"]:
        # A refused move's example draws that move held, with its reason.
        assert entry["example"]["blocked"] == {entry["transition"]: entry["reason"]}
        assert entry["transition"] in {e["transition_id"] for e in entry["example"]["enabled"]}


def test_examples_are_the_state_with_the_least_work_in_flight(routed) -> None:
    """Of the 16 states where cutting would finish V1's semi in V1, the
    example is the one with nothing else going on: that one part, both
    vises in the CNC, grippers free."""
    entry = next(e for e in routed.summary()["blocked"] if e["transition"] == "do_machine")
    assert entry["example"]["description"] == (
        "gripper_free G1 G2 · machine_v1 V1[semi] · machine_v2 V2 · robot_free R1")


# --------------------------------------------------------------------------- #
# Durations: how long each move takes, declared by the workflow               #
# --------------------------------------------------------------------------- #

DURATIONS = {"arm.moveL": 2, "gripper1.grasp": 1, "gripper2.grasp": 1,
             "gripper1.release": 1, "gripper2.release": 1, "machine.run": 6}


def test_a_transition_takes_the_sum_of_its_phases() -> None:
    from petri.safety import list_workflows, load_workflow

    ticks = load_workflow(list_workflows()["torquestation_routing"]).ticks
    assert ticks == {"unload_V1": 4, "unload_V2": 4, "pick": 6, "load": 4,
                     "do_machine": 6, "pick_part": 3, "place_held": 3, "place_done": 5}


@pytest.mark.parametrize("change, message", [
    ({"machine.run": None}, r"no duration for \['machine.run'\]"),
    ({"machine.spin": 3}, r"no phase issues: \['machine.spin'\]"),
    ({"gripper2.grasp": 2}, r"takes \[1, 2\] ticks depending on the device"),
    ({"arm.moveL": -1}, "whole ticks"),
])
def test_durations_are_checked_against_the_net(change, message) -> None:
    durations = {**DURATIONS, **change}
    durations = {k: v for k, v in durations.items() if v is not None}
    with pytest.raises(ValueError, match=message):
        SafeSet(TORQUESTATION, durations=durations)


def test_deliver_names_the_sinks_that_count(tmp_path) -> None:
    """A cell with a scrap bin: offcuts land in a sink too, and must not
    count as delivered parts."""
    net = tmp_path / "scrap.yaml"
    net.write_text(
        "places: {source: {}, work: {capacity: 1}, output: {}, scrap: {}}\n"
        "transitions:\n"
        "  cut: {consume: [{place: source, bind: p}],\n"
        "        produce: [{place: work, ref: p}, {place: scrap, pack: [], kind: offcut}]}\n"
        "  out: {consume: [{place: work, bind: p}], produce: [{place: output, ref: p}]}\n"
        "marking: {source: [{label: P1}]}\n")
    everything = SafeSet(net)
    parts_only = SafeSet(net, deliver=["output"])
    assert everything.delivers == {"output", "scrap"}
    assert parts_only.delivers == {"output"}
    # Cutting drops an offcut in the scrap bin: a delivery only by default.
    assert len(everything._delivering) > len(parts_only._delivering)
    with pytest.raises(ValueError, match=r"not sinks: \['work'\]"):
        SafeSet(net, deliver=["work"])
