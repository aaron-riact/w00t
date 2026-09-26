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


# --------------------------------------------------------------------------- #
# Steering by the rhythm                                                      #
# --------------------------------------------------------------------------- #

def _timed_run(rhythm, mode, ticks=400):
    """Torquestation with every phase exactly as long as the workflow says,
    pumped once per tick: the cell the timed plan was made for."""
    from dataclasses import replace
    from petri.engine import PetriEngine
    from petri.net import Phase
    from petri.scenarios import load_scenario, override_source_parts
    from petri.scheduler import RoundRobin

    safe, d = rhythm.safe, rhythm.safe.durations

    def ticks_of(p):
        dev = "gripper1" if p.command.device_id.startswith("$") else p.command.device_id
        return d[f"{dev}.{p.command.name}"]

    net = load_scenario(safe.path)
    override_source_parts(net, 500)
    net = replace(net, transitions={
        tid: replace(t, static_phases=tuple(Phase(p.name, ticks_of(p)) for p in t.static_phases))
        for tid, t in net.transitions.items()})
    engine = PetriEngine(net, history=False)
    engine.set_goal_override(mode != "goal table")
    scheduler, delivered_at, fallbacks = RoundRobin(), [], 0
    for tick in range(ticks):
        enabled = engine.enabled_transitions()
        if mode != "goal table":
            enabled = safe.filter(engine, enabled)
            best = rhythm.best_moves(engine, enabled) if mode == "throughput" else None
            if best is None:
                fallbacks += mode == "throughput"
                enabled = safe.fewest_moves(engine, enabled)
            else:
                enabled = best
        choice = scheduler.choose(enabled)
        if choice:
            engine.fire(choice[0].id, [tok.id for tok in choice[1]])
        before = len(engine.net.places["output"].tokens)
        engine.tick()
        delivered_at += [tick] * (len(engine.net.places["output"].tokens) - before)
    return delivered_at, fallbacks


def test_steering_by_the_rhythm_delivers_what_the_model_promises(rhythm) -> None:
    """Lead-in, then the first part 36 ticks into the 37-tick cycle, then
    one every 37: exactly the model's schedule, never falling back."""
    delivered_at, fallbacks = _timed_run(rhythm, "throughput")
    lead_in, loop = rhythm.cycle()
    first = len(lead_in) + next(i for i, (_, _, d) in enumerate(loop) if d)
    assert fallbacks == 0
    assert delivered_at == list(range(first, 400, len(loop)))


def test_the_rhythm_beats_the_goal_table_and_fewest_moves(rhythm) -> None:
    throughput, _ = _timed_run(rhythm, "throughput")
    goal_table, _ = _timed_run(rhythm, "goal table")
    fewest_moves, _ = _timed_run(rhythm, "fewest_moves")
    assert (len(throughput), len(goal_table), len(fewest_moves)) == (9, 8, 6)


def test_the_rhythm_stands_down_when_supply_runs_out(rhythm) -> None:
    """Its steady state counts on endless supply: with the source empty the
    plan says nothing, and draining the cell falls to fewest_moves."""
    from petri.engine import PetriEngine
    from petri.scenarios import load_scenario

    net = load_scenario(rhythm.safe.path)
    for tok in list(net.places["source"].tokens):
        net.places["source"].remove(tok)
    engine = PetriEngine(net, history=False)
    engine.set_goal_override(True)
    assert rhythm.best_moves(engine, engine.enabled_transitions()) is None


def test_the_rhythm_summary_steps_through_one_cycle(rhythm) -> None:
    summary = rhythm.summary()
    assert (summary["parts"], summary["ticks"], summary["lead_in"]) == (1, 37, 50)
    moves = [(e["tick"], e["move"]) for e in summary["cycle"]]
    assert (31, "do_machine") in moves and (32, "place_done") in moves
    # The tick after the machine starts, it is still cutting while the robot
    # takes the done part to the output: the frame shows both.
    frame = next(e["example"] for e in summary["cycle"] if e["move"] == "place_done")
    assert [i["transition_id"] for i in frame["instances"]] == ["do_machine"]
    # Captions name the move by its label, as the canvas does.
    assert frame["description"].startswith("+32 of 37: place done part — ")


def test_example_parts_carry_no_label(rhythm) -> None:
    """The analysis forgets part identity; its examples must not call every
    part P1, as copying the declared raw part used to."""
    labels = [t["data"].get("label") for e in rhythm.summary()["cycle"]
              for toks in e["example"]["marking"].values() for t in toks
              if t.get("kind") == "part"]
    labels += [t["parts"]["part"]["data"].get("label") for e in rhythm.summary()["cycle"]
               for toks in e["example"]["marking"].values() for t in toks
               if "part" in t.get("parts", {})]
    assert labels and set(labels) == {None}
