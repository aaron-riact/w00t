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
