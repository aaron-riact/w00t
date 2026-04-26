"""End-to-end test: the machine-tending scenario should drive parts to output."""
from __future__ import annotations

from petri import PetriEngine, FirstAvailable, RoundRobin
from petri.scenarios import machine_tending


def _run_until_idle(eng: PetriEngine, sched, max_ticks: int = 500) -> int:
    for _ in range(max_ticks):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, binding = choice
            eng.fire(t.id, [tok.id for tok in binding])
        # Stop if nothing is enabled AND nothing is running.
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            return eng.tick
        eng.step()
    raise RuntimeError("scenario did not finish in time")


def test_machine_tending_drives_all_parts_to_output():
    net = machine_tending.build()
    eng = PetriEngine(net)
    raw_count = len(net.places["raw"].tokens)
    _run_until_idle(eng, FirstAvailable())
    assert len(net.places["output"].tokens) == raw_count
    # All resources returned to their free pools.
    assert len(net.places["robot_free"].tokens) == 1
    assert len(net.places["cnc_free"].tokens) == 2
    assert len(net.places["washer_free"].tokens) == 1


def test_two_cncs_run_in_parallel():
    """Both CNCs should be in use at some moment — that's the parallelism payoff."""
    net = machine_tending.build()
    eng = PetriEngine(net)
    sched = RoundRobin()
    seen_two_busy = False
    for _ in range(500):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, b = choice
            eng.fire(t.id, [tok.id for tok in b])
        # Count parts currently in or done at CNCs.
        in_cnc = len(net.places["in_cnc"].tokens) + len(net.places["cnc_done"].tokens)
        # Plus parts being machined right now (running `machine` instances).
        running_machine = sum(
            1 for i in eng.instances.values()
            if i.state.value == "running" and i.transition_id == "machine"
        )
        if in_cnc + running_machine >= 2:
            seen_two_busy = True
            break
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            break
        eng.step()
    assert seen_two_busy, "expected both CNCs to be in use simultaneously"
