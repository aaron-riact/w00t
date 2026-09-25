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
    doomed = [k for k in safe.graph if k not in safe.safe]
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
