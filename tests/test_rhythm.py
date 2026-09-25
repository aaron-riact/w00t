"""The cell's best rhythm: throughput from declared durations (prototype)."""
from __future__ import annotations

import pytest

from petri.rhythm import Rhythm
from petri.safety import list_workflows, load_workflow


@pytest.fixture(scope="module")
def rhythm() -> Rhythm:
    return Rhythm(load_workflow(list_workflows()["torquestation_routing"]))


def test_a_workflow_without_durations_has_no_rhythm() -> None:
    from petri.safety import SafeSet
    from petri.scenarios import list_scenarios

    with pytest.raises(ValueError, match="declares no durations"):
        Rhythm(SafeSet(list_scenarios()["torquestation_goals"]))


def test_the_timed_state_space_is_closed_and_every_state_can_wait(rhythm) -> None:
    assert rhythm.start in rhythm.steps
    for k, steps in rhythm.steps.items():
        assert any(action is None for action, _, _ in steps), k   # waiting is a step
        for _, k2, _ in steps:
            assert k2 in rhythm.steps


def test_the_machine_can_cut_while_the_robot_works(rhythm) -> None:
    """The overlap an untimed search cannot express: do_machine running
    alongside a robot move."""
    overlapping = [k for k in rhythm.steps
                   if len(k[1]) == 2 and "do_machine" in {r[0] for r in k[1]}]
    assert overlapping


def test_the_timed_search_never_leaves_the_safe_set(rhythm) -> None:
    """Moves are judged on the state once everything running has landed —
    the same judgement the runtime filter makes."""
    for k in rhythm.steps:
        assert rhythm.projected(k) in rhythm.safe.safe, k


# --------------------------------------------------------------------------- #
# The best rhythm                                                             #
# --------------------------------------------------------------------------- #

def test_howard_finds_the_better_of_two_cycles() -> None:
    """a⇄b delivers 1 part every 2 steps; c→d→e→c delivers 3 every 3.
    From a the cell can also reach c; from e it cannot go back to a."""
    from fractions import Fraction
    from petri.rhythm import _howard

    steps = {
        "a": [(None, "b", 0), ("go", "c", 0)],
        "b": [(None, "a", 1)],
        "c": [(None, "d", 1)], "d": [(None, "e", 1)], "e": [(None, "c", 1)],
    }
    gain, bias, policy = _howard(steps)
    assert gain["a"] == gain["c"] == Fraction(1)
    assert steps["a"][policy["a"]][1] == "c"
    assert gain["b"] == Fraction(1)       # b reaches the better cycle through a


def test_howard_prefers_the_sooner_of_two_equal_rhythms() -> None:
    """Both routes end in the same one-part-per-step loop; the bias picks the
    route that delivers on the way."""
    from petri.rhythm import _howard

    steps = {
        "s": [("slow", "x", 0), ("fast", "loop", 1)],
        "x": [(None, "loop", 0)],
        "loop": [(None, "loop", 1)],
    }
    _, _, policy = _howard(steps)
    assert steps["s"][policy["s"]][0] == "fast"


def test_torquestation_is_robot_bound_at_one_part_every_37_ticks(rhythm) -> None:
    """The robot's moves per part sum to 36 ticks, and the pump fires one
    move per tick, so the machine's start costs the robot one: 37. The
    machine's 6 ticks of cutting overlap the robot's work. (Karp's algorithm
    agrees on 1/37 — checked once; too slow to run here.)"""
    from fractions import Fraction

    assert rhythm.best == Fraction(1, 37)
    _, loop = rhythm.cycle()
    assert Fraction(sum(d for _, _, d in loop), len(loop)) == rhythm.best
    report = rhythm.report()
    assert "best steady state: 1 part every 37 ticks" in report
    assert "do_machine" in report
