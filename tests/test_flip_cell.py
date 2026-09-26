"""The second cell, set up the whole way: physics net, interlock rules,
durations, rhythm — flip_cell with flip_cell_interlocks.

The net is what the equipment can do, the dangerous moves included; every
interlock is a rule in the workflow."""
from __future__ import annotations

import asyncio
from collections import Counter
from fractions import Fraction

import pytest

from petri.rhythm import Rhythm
from petri.safety import SafeSet, list_workflows, load_workflow
from petri.scenarios import list_scenarios

LOOSE_PART = "in_chuck, chuck_open, arm_out"
CLOSED_AND_CLAMPED = "door_open | chuck_open"


@pytest.fixture(scope="module")
def safe():
    return load_workflow(list_workflows()["flip_cell_interlocks"])


@pytest.fixture(scope="module")
def rhythm(safe):
    return Rhythm(safe)


def _with(**rules):
    return SafeSet(list_scenarios()["flip_cell"], deliver=["output"], durations={}, **rules)


# --------------------------------------------------------------------------- #
# The interlocks, as rules                                                    #
# --------------------------------------------------------------------------- #

def test_the_interlocks_trim_the_physics_and_strand_nothing(safe) -> None:
    assert safe.start in safe.safe
    report = safe.report()
    for line in ["never in_chuck, chuck_open, arm_out: removes 128 states",
                 "never_fire close_door when arm_in: bans it in 138 states",
                 "never_fire enter when door_closed: bans it in 94 states",
                 "never_fire op1 when door_open | chuck_open: bans it in 44 states",
                 "never_fire op2 when door_open | chuck_open: bans it in 44 states",
                 "0 of them doomed only by the rules"]:
        assert line in report


def test_every_interlock_blocks_its_move_and_says_why(safe) -> None:
    blocked = safe.blocked()
    for tid, reason in [("close_door", "never_fire close_door when arm_in"),
                        ("enter", "never_fire enter when door_closed"),
                        ("op1", f"never_fire op1 when {CLOSED_AND_CLAMPED}"),
                        ("op2", f"never_fire op2 when {CLOSED_AND_CLAMPED}"),
                        ("leave", f"never {LOOSE_PART}"),
                        ("unclamp", f"never {LOOSE_PART}")]:
        assert (tid, f"breaks {reason}") in blocked, tid
    for key in blocked[("close_door", "breaks never_fire close_door when arm_in")]:
        assert "arm_in R1" in safe.describe(key)


def test_never_cutting_with_the_arm_inside_follows_from_the_rest(rhythm) -> None:
    """No rule says it. The door must be closed to cut, it never closes on the
    arm, and the arm never drives into it — so in every reachable timed state
    where the machine cuts, the arm is outside, the door shut, the chuck tight."""
    place = lambda k, pid: next((toks for p, toks in k[0] if p == pid), ())
    cutting = [k for k in rhythm.steps if any(run[0] in ("op1", "op2") for run in k[1])]
    assert cutting
    for k in cutting:
        assert not place(k, "arm_in") and not place(k, "door_open") and not place(k, "chuck_open")


def test_offcuts_do_not_count_as_deliveries(safe) -> None:
    assert safe.delivers == {"output"}
    assert "catcher" in safe.sinks


def test_the_rhythm_swaps_parts_in_one_visit(rhythm) -> None:
    """Two parts every 62 ticks, 31 each — against 41 for one part at a
    time. With a part in each gripper, taking the finished one out and
    loading the waiting one share a single visit through the door."""
    assert rhythm.best == Fraction(1, 31)
    _, loop = rhythm.cycle()
    moves = [a[0] for a, _, _ in loop if a]
    take_then_load = sum(1 for a, b in zip(moves, moves[1:]) if (a, b) == ("take", "load"))
    assert take_then_load >= 2


# --------------------------------------------------------------------------- #
# Pumped, with and without the rules                                          #
# --------------------------------------------------------------------------- #

def _pump(workflow, steps=600):
    from petri.runtime import Session, SessionConfig, pump_loop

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


def test_without_the_rules_round_robin_drives_into_the_closed_door(safe) -> None:
    """The physics alone lets the arm drive into a closed door, and round
    robin does — dozens of times — and makes nothing."""
    from petri.engine import PetriEngine
    from petri.scenarios import load_scenario
    from petri.scheduler import RoundRobin

    engine = PetriEngine(load_scenario(safe.path), history=False)
    scheduler, broke = RoundRobin(), Counter()
    for _ in range(600):
        choice = scheduler.choose(engine.enabled_transitions())
        if choice:
            t, consumed = choice
            marking = {pid: list(p.tokens) for pid, p in engine.net.places.items()}
            for pid, tok in engine.pending_outputs():
                marking[pid].append(tok)
            if t.id in safe.banned_in(marking):
                broke[t.id] += 1
            engine.fire(t.id, [tok.id for tok in consumed])
        engine.tick()
    assert engine.net.places["output"].tokens == []
    assert broke["enter"] > 50


def test_the_plan_waits_rather_than_fidget() -> None:
    """While the robot is busy, clamping the empty chuck and unclamping it
    again cost nothing and tied with waiting, and round robin picked them.
    When waiting is as good as any move, the pump now makes none."""
    from petri.runtime import Session, SessionConfig, _step_once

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

def test_one_state_rule_does_the_work_of_two_move_rules(rhythm) -> None:
    """'Never the arm inside with the door closed', as a state rule, forbids
    both ways into that state — closing the door on the arm, and driving the
    arm into the closed door — which the workflow bans as two moves."""
    as_state = _with(never=[LOOSE_PART, "arm_in, door_closed"],
                     never_fire={"op1": CLOSED_AND_CLAMPED, "op2": CLOSED_AND_CLAMPED})
    blocked = as_state.blocked()
    rule = "breaks never arm_in, door_closed"
    assert len(blocked[("close_door", rule)]) == 138
    assert len(blocked[("enter", rule)]) == 94
    assert Rhythm(as_state).best == rhythm.best


def test_the_runtime_verdict_names_the_move_rule(safe) -> None:
    from petri.engine import PetriEngine
    from petri.scenarios import load_scenario

    engine = PetriEngine(load_scenario(safe.path))
    ids = lambda tid: [tok.id for tok in engine.enabled_bindings(engine.net.transitions[tid])[0][0]]
    assert safe.verdict(engine, "enter", ids("enter")) == (
        "would break never_fire enter when door_closed")
    for tid in ("open_door", "enter"):
        engine.fire(tid)
        while engine.instances:
            engine.tick()
    assert safe.verdict(engine, "close_door", ids("close_door")) == (
        "would break never_fire close_door when arm_in")


def test_move_rules_are_checked_at_load() -> None:
    with pytest.raises(ValueError, match=r"unknown transitions: \['slam_door'\]"):
        _with(never_fire={"slam_door": "arm_in"})
    with pytest.raises(ValueError, match="unknown place 'arm_inside'"):
        _with(never_fire={"close_door": "arm_inside"})


def test_a_workflow_file_takes_move_rules(tmp_path) -> None:
    path = tmp_path / "w.yaml"
    path.write_text("net: flip_cell\ndeliver: [output]\n"
                    "never_fire:\n  close_door: arm_in\n")
    assert load_workflow(path).bans == {"close_door": "arm_in"}


def test_the_summary_lists_move_rules_with_an_example(safe) -> None:
    bans = {b["transition"]: b for b in safe.summary()["bans"]}
    assert set(bans) == {"close_door", "enter", "op1", "op2"}
    ban = bans["close_door"]
    assert ban["when"] == "arm_in"
    assert ban["example"]["blocked"] == {"close_door": "breaks never_fire close_door when arm_in"}
    assert "arm_in R1" in ban["example"]["description"]


def test_a_move_rule_counts_the_states_where_it_bans_a_possible_move(safe) -> None:
    """Counted where the move could actually be made — as the blocked list
    counts it — not wherever the rule's condition happens to hold."""
    bans = {b["transition"]: b for b in safe.summary()["bans"]}
    blocked = safe.blocked()
    for tid in bans:
        (key,) = [k for k in blocked if k[0] == tid and "never_fire" in k[1]]
        assert bans[tid]["states"] == len(blocked[key])
