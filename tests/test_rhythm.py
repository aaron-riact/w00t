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
