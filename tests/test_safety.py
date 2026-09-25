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

TORQUESTATION = list_scenarios()["torquestation_goals"]


@pytest.fixture(scope="module")
def safe() -> SafeSet:
    return SafeSet(TORQUESTATION)


def _run(safe: SafeSet, seed: int, *, filtered: bool, steps: int = 300) -> PetriEngine:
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
    scheduler = RandomChoice(seed)
    for _ in range(steps):
        enabled = engine.enabled_transitions()
        if filtered:
            enabled = safe.filter(engine, enabled)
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
# What the filter refuses, said so an author can check it                     #
# --------------------------------------------------------------------------- #

def test_describe_names_what_sits_where(safe) -> None:
    assert safe.describe(safe.start) == (
        "gripper_free G1 G2 · machine_v2 V2 · robot_free R1 · station V1")


def test_the_physics_alone_refuses_only_the_last_gripper_while_v2_is_full(safe) -> None:
    """The one doomed situation has one way in: pick_part lifting V1's semi
    into the last free gripper while the other holds a semi and V2 a part."""
    refused = safe.refused()
    assert list(refused) == [("pick_part", "dooms the cell")]
    for key in refused[("pick_part", "dooms the cell")]:
        line = safe.describe(key)
        assert "holding G1[semi]" in line or "holding G2[semi]" in line
        assert "station V1[semi]" in line
        assert "V2[" in line


def test_the_routing_rules_refuse_the_moves_that_break_them(routed) -> None:
    refused = routed.refused()
    assert ("do_machine", "breaks never ?machine_v1.part.state=done") in refused
    assert ("pick", "breaks never ?station.vise=V2, ?station.part.state=raw") in refused
    assert ("pick_part", "dooms the cell") in refused
    report = routed.report()
    assert "moves the filter refuses:" in report
    assert "do_machine  breaks never ?machine_v1.part.state=done  (in 16 states), e.g." in report
