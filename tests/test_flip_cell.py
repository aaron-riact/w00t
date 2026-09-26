"""The second cell, set up the whole way: physics net, interlock rules,
durations, rhythm — flip_cell with flip_cell_interlocks."""
from __future__ import annotations

import asyncio
from fractions import Fraction

import pytest

from petri.rhythm import Rhythm
from petri.safety import list_workflows, load_workflow


@pytest.fixture(scope="module")
def safe():
    return load_workflow(list_workflows()["flip_cell_interlocks"])


def test_the_interlocks_trim_the_physics_and_strand_nothing(safe) -> None:
    assert safe.start in safe.safe
    report = safe.report()
    assert "never arm_in, door_closed: removes 178 states" in report
    assert "never in_chuck, chuck_open, arm_out: removes 128 states" in report
    assert "0 of them doomed only by the rules" in report


def test_the_filter_refuses_closing_the_door_on_the_arm(safe) -> None:
    refused = safe.blocked()
    assert ("close_door", "breaks never arm_in, door_closed") in refused
    for key in refused[("close_door", "breaks never arm_in, door_closed")]:
        assert "arm_in R1" in safe.describe(key)
    # Leaving, or unclamping from outside, would leave the part loose.
    rule = "breaks never in_chuck, chuck_open, arm_out"
    assert ("leave", rule) in refused and ("unclamp", rule) in refused


def test_offcuts_do_not_count_as_deliveries(safe) -> None:
    assert safe.delivers == {"output"}
    assert "catcher" in safe.sinks


def test_the_rhythm_swaps_parts_in_one_visit(safe) -> None:
    """Two parts every 62 ticks, 31 each — against 41 for one part at a
    time. With a part in each gripper, taking the finished one out and
    loading the waiting one share a single visit through the door."""
    rhythm = Rhythm(safe)
    assert rhythm.best == Fraction(2, 62)
    _, loop = rhythm.cycle()
    moves = [a[0] for a, _, _ in loop if a]
    take_then_load = sum(1 for a, b in zip(moves, moves[1:]) if (a, b) == ("take", "load"))
    assert take_then_load >= 2


def _pump(workflow, steps=600):
    from petri.runtime import Session, SessionConfig, pump_loop
    from petri.scenarios import list_scenarios

    async def run():
        session = Session(SessionConfig(list_scenarios(), "flip_cell"), workflow=workflow)
        session.running = True
        session.tick_ms = 1
        await pump_loop(session, max_steps=steps)
        return session

    return asyncio.run(run()).engine


def test_with_the_workflow_every_part_is_made_and_the_pump_rests() -> None:
    engine = _pump("flip_cell_interlocks")
    assert [t.data["state"] for t in engine.net.places["output"].tokens] == ["done"] * 4
    assert len(engine.net.places["catcher"].tokens) == 4
    assert engine.clock < 600                      # idle once supply ran out


def test_without_it_round_robin_wedges_the_cell() -> None:
    """The physics alone lets round robin fill both grippers with the chuck
    occupied — the doomed state — and shuffle the door forever."""
    engine = _pump(None)
    assert engine.net.places["output"].tokens == []
    assert engine.clock == 600


def test_the_plan_waits_rather_than_fidget() -> None:
    """While the robot is busy, clamping the empty chuck and unclamping it
    again cost nothing and tied with waiting, and round robin picked them.
    When waiting is as good as any move, the pump now makes none."""
    from petri.runtime import Session, SessionConfig, _step_once
    from petri.scenarios import list_scenarios

    session = Session(SessionConfig(list_scenarios(), "flip_cell"),
                      workflow="flip_cell_interlocks")
    fired = []
    for _ in range(60):
        before = len(session.engine.events)
        _step_once(session)
        fired += [e.payload["transition_id"] for e in list(session.engine.events)[before:]
                  if e.type == "transition_fired"]
    assert not any((a, b) == ("clamp", "unclamp") for a, b in zip(fired, fired[1:]))
    assert fired[:8] == ["pick", "open_door", "enter", "load", "clamp", "leave", "close_door", "op1"]


# --------------------------------------------------------------------------- #
# never_fire: rules that ban a move while a condition holds                   #
# --------------------------------------------------------------------------- #

LOOSE_PART = "in_chuck, chuck_open, arm_out"


def _with(**rules):
    from petri.safety import SafeSet
    from petri.scenarios import list_scenarios

    return SafeSet(list_scenarios()["flip_cell"], deliver=["output"], durations={}, **rules)


@pytest.fixture(scope="module")
def as_move_rule():
    return _with(never=[LOOSE_PART], never_fire={"close_door": "arm_in"})


def test_a_move_rule_does_what_the_state_rule_did(safe, as_move_rule) -> None:
    """'The door never closes on the arm' read as a state rule (never arm_in
    and door_closed together) and as a move rule (never fire close_door when
    arm_in): closing the door is the only way into that state, so both block
    the same moves and give the same best rhythm."""
    state_rule = [ks for (tid, _), ks in safe.blocked().items() if tid == "close_door"]
    move_rule = as_move_rule.blocked()[("close_door", "breaks never_fire close_door when arm_in")]
    assert len(move_rule) == sum(len(ks) for ks in state_rule) == 138
    assert Rhythm(as_move_rule).best == Rhythm(safe).best == Fraction(2, 62)
    assert "never_fire close_door when arm_in: bans it in" in as_move_rule.report()


def test_the_runtime_verdict_names_the_move_rule(as_move_rule) -> None:
    from petri.engine import PetriEngine
    from petri.scenarios import list_scenarios, load_scenario

    engine = PetriEngine(load_scenario(list_scenarios()["flip_cell"]))
    for tid in ("open_door", "enter"):
        engine.fire(tid)
        while engine.instances:
            engine.tick()
    ids = [tok.id for tok in engine.enabled_bindings(engine.net.transitions["close_door"])[0][0]]
    assert as_move_rule.verdict(engine, "close_door", ids) == (
        "would break never_fire close_door when arm_in")


def test_move_rules_are_checked_at_load() -> None:
    with pytest.raises(ValueError, match=r"unknown transitions: \['slam_door'\]"):
        _with(never_fire={"slam_door": "arm_in"})
    with pytest.raises(ValueError, match="unknown place 'arm_inside'"):
        _with(never_fire={"close_door": "arm_inside"})


def test_a_workflow_file_takes_move_rules(tmp_path) -> None:
    from petri.safety import load_workflow

    path = tmp_path / "w.yaml"
    path.write_text("net: flip_cell\ndeliver: [output]\n"
                    "never_fire:\n  close_door: arm_in\n")
    assert load_workflow(path).bans == {"close_door": "arm_in"}


def test_the_summary_lists_move_rules_with_an_example(as_move_rule) -> None:
    (ban,) = as_move_rule.summary()["bans"]
    assert (ban["transition"], ban["when"]) == ("close_door", "arm_in")
    assert ban["states"] > 0
    assert ban["example"]["blocked"] == {"close_door": "breaks never_fire close_door when arm_in"}
    assert "arm_in R1" in ban["example"]["description"]


def test_a_move_rule_counts_the_states_where_it_bans_a_possible_move(as_move_rule) -> None:
    """Counted where the move could actually be made — as the blocked list
    counts it — not wherever the rule's condition happens to hold."""
    (ban,) = as_move_rule.summary()["bans"]
    blocked = as_move_rule.blocked()[("close_door", "breaks never_fire close_door when arm_in")]
    assert ban["states"] == len(blocked) == 138
    assert "never_fire close_door when arm_in: bans it in 138 states" in as_move_rule.report()
