"""End-to-end tests for the YAML scenario loader + the bundled scenarios."""
from __future__ import annotations

from pathlib import Path

import pytest

from petri import FirstAvailable, PetriEngine, ResourceToken, RoundRobin
from petri.scenarios import list_scenarios, load_scenario


SCENARIOS = list_scenarios()


def _drive_to_completion(eng: PetriEngine, sched, max_ticks: int = 2000) -> int:
    """Fire any enabled transition; tick once per loop until idle.

    With per-arc min_age guards, a place may transiently have no enabled
    transitions while its tokens age towards eligibility. We therefore
    require a short run of consecutive truly-idle iterations before
    declaring quiescence, so aging has a chance to re-enable progress.
    """
    quiet = 0
    for _ in range(max_ticks):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, consumed = choice
            eng.fire(t.id, [tok.id for tok in consumed])
            quiet = 0
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            quiet += 1
            if quiet >= 8:
                return eng.clock
        else:
            quiet = 0
        eng.tick()
    raise RuntimeError("scenario did not finish in time")


def test_yaml_scenarios_are_discovered() -> None:
    assert "machine_tending" in SCENARIOS
    assert "wash_heavy" in SCENARIOS


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
def test_yaml_scenario_loads_and_validates(scenario_id: str) -> None:
    net = load_scenario(SCENARIOS[scenario_id])
    assert net.places and net.transitions
    # round-trip serialisation
    d = net.to_dict()
    assert d["name"] == scenario_id


def test_machine_tending_runs_to_completion() -> None:
    net = load_scenario(SCENARIOS["machine_tending"])
    initial = len(net.places["raw"].tokens)
    eng = PetriEngine(net)
    _drive_to_completion(eng, FirstAvailable())
    assert len(net.places["output"].tokens) == initial
    # All resources back in their free pools.
    assert len(net.places["robot_free"].tokens) == 1
    assert len(net.places["cnc_free"].tokens) == 2
    assert len(net.places["washer_free"].tokens) == 1


def test_machine_tending_uses_two_cncs_in_parallel() -> None:
    """Both CNCs should be holding parts simultaneously — that's the parallelism
    payoff. The robot serialises pick/load/unload, so machining itself often
    runs sequentially; what matters is both CNC slots are in use at once."""
    net = load_scenario(SCENARIOS["machine_tending"])
    eng = PetriEngine(net)
    sched = RoundRobin()
    seen_two_busy = False
    for _ in range(2000):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, consumed = choice
            eng.fire(t.id, [tok.id for tok in consumed])
        cnc_in_use = (
            len(net.places["in_cnc"].tokens)
            + len(net.places["cnc_done"].tokens)
            + sum(1 for i in eng.instances.values()
                  if i.state.value == "running" and i.transition_id == "machine")
        )
        if cnc_in_use >= 2:
            seen_two_busy = True
            break
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            break
        eng.tick()
    assert seen_two_busy, "expected both CNC slots to be in use simultaneously"


def test_wash_heavy_runs_to_completion() -> None:
    net = load_scenario(SCENARIOS["wash_heavy"])
    initial = len(net.places["raw"].tokens)
    eng = PetriEngine(net)
    _drive_to_completion(eng, FirstAvailable())
    assert len(net.places["output"].tokens) == initial
    assert len(net.places["washer_free"].tokens) == 3
    assert len(net.places["cnc_free"].tokens) == 1


def test_wash_heavy_uses_multiple_washers_in_parallel() -> None:
    """The bottleneck inverts — multiple washer slots should be in use."""
    net = load_scenario(SCENARIOS["wash_heavy"])
    eng = PetriEngine(net)
    sched = RoundRobin()
    seen_two_washers = False
    for _ in range(2000):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, consumed = choice
            eng.fire(t.id, [tok.id for tok in consumed])
        washers_in_use = (
            len(net.places["in_washer"].tokens)
            + len(net.places["washed"].tokens)
            + sum(1 for i in eng.instances.values()
                  if i.state.value == "running" and i.transition_id == "wash")
        )
        if washers_in_use >= 2:
            seen_two_washers = True
            break
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            break
        eng.tick()
    assert seen_two_washers, "expected at least two washer slots in use"


def test_robot_is_consumed_by_place_out() -> None:
    """The robot token rides inside the composite through the washer
    pipeline and is returned by place_out, not by wash_load.

    Previously wash_load returned the robot to robot_free so it could
    do other work during the wash cycle, but that created a deadlock
    when the robot was grabbed by a concurrent unload before place_out
    could fire.  Now the robot stays in the composite (passed through
    wash via ref, unpacked by place_out) so it's always available when
    place_out fires.
    """
    net = load_scenario(SCENARIOS["machine_tending"])
    eng = PetriEngine(net)

    def _pick_token_ids(*place_ids: str) -> list[str]:
        return [net.places[pid].tokens[0].id for pid in place_ids]

    # Fire pick once to start a part through the system.
    eng.fire("pick", _pick_token_ids("raw", "robot_free", "cnc_free"))
    for _ in range(3):
        eng.tick()

    # Fire load
    eng.fire("load", _pick_token_ids("holding_in"))
    for _ in range(3):
        eng.tick()

    # Fire machine
    eng.fire("machine", _pick_token_ids("in_cnc"))
    for _ in range(4):
        eng.tick()

    # Fire unload — robot is consumed from robot_free, packed into holding_out
    eng.fire("unload", _pick_token_ids("cnc_done", "robot_free"))
    for _ in range(3):
        eng.tick()

    # At this point: holding_out has the composite, robot_free is empty.
    # Fire wash_load — robot goes into the in_washer composite, NOT to robot_free.
    eng.fire("wash_load", _pick_token_ids("holding_out", "washer_free"))
    for _ in range(1):
        eng.tick()
    assert len(net.places["robot_free"].tokens) == 0, \
        "robot should NOT be returned by wash_load"
    assert any(
        getattr(t, "resource_id", None) == "R1"
        for place_id in ("in_washer", "washed")
        for t in _collect_all_tokens(net.places[place_id].tokens)
    ), "robot should be inside the washer composite"

    # Fire wash (consumes in_washer, produces to washed — robot stays inside)
    eng.fire("wash")
    for _ in range(3):
        eng.tick()
    assert len(net.places["robot_free"].tokens) == 0, \
        "robot still not free during wash"
    assert any(
        getattr(t, "resource_id", None) == "R1"
        for t in _collect_all_tokens(net.places["washed"].tokens)
    ), "robot should be in washed composite"

    # Fire place_out — robot is unpacked from the composite and returned
    eng.fire("place_out")
    for _ in range(4):
        eng.tick()
    assert len(net.places["robot_free"].tokens) == 1, \
        "robot should be back in robot_free after place_out"
    assert getattr(net.places["robot_free"].tokens[0], "resource_id", "") == "R1"


def _collect_all_tokens(tokens):
    """Yield all tokens and their sub-tokens (for composite traversal)."""
    for t in tokens:
        yield t
        if t.parts:
            yield from _collect_all_tokens(t.parts.values())


def test_marking_creates_correct_token_kinds() -> None:
    net = load_scenario(SCENARIOS["machine_tending"])
    raw_tokens = net.places["raw"].tokens
    assert all(t.kind == "part" for t in raw_tokens)
    assert all(t.data["label"].startswith("P") for t in raw_tokens)
    free = net.places["robot_free"].tokens
    assert all(isinstance(t, ResourceToken) for t in free)
    assert {t.resource_id for t in free} == {"R1"}
