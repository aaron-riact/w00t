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

LOOSE_PART = "in_chuck, chuck_open"               # handovers both-closed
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
    for line in ["never in_chuck, chuck_open: removes 896 states",
                 "never_fire close_door when arm_in: bans it in 570 states",
                 "never_fire enter when door_closed: bans it in 570 states",
                 "never_fire op1 when door_open | chuck_open: bans it in 90 states",
                 "never_fire op2 when door_open | chuck_open: bans it in 90 states",
                 "0 of them doomed only by the rules"]:
        assert line in report


def test_every_interlock_blocks_its_move_and_says_why(safe) -> None:
    blocked = safe.blocked()
    for tid, reason in [("close_door", "never_fire close_door when arm_in"),
                        ("enter", "never_fire enter when door_closed"),
                        ("op1", f"never_fire op1 when {CLOSED_AND_CLAMPED}"),
                        ("op2", f"never_fire op2 when {CLOSED_AND_CLAMPED}"),
                        ("chuck.release", f"never {LOOSE_PART}"),    # into the open chuck
                        ("unclamp", f"never {LOOSE_PART}")]:         # before the gripper holds it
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
    """A part every 34 ticks. With a part in each gripper, taking the cut
    one out of the chuck and putting the waiting one in share a single
    visit through the door."""
    assert rhythm.best == Fraction(1, 34)
    _, (_, loop, _), _ = rhythm.batch_sections(12)
    moves = [step[0][0] for _, _, step in loop if step[0]]
    swaps = sum(1 for a, b in zip(moves, moves[1:]) if (a, b) == ("chuck.withdraw", "chuck.insert"))
    assert swaps >= 2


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


def test_with_the_workflow_every_part_is_made_in_the_fastest_time() -> None:
    """The pump follows the batch plan to the last part: it rests at the
    fastest finish there is: 144 ticks."""
    engine = _pump("flip_cell_interlocks")
    assert [t.data["state"] for t in engine.net.places["output"].tokens] == ["done"] * 4
    assert len(engine.net.places["catcher"].tokens) == 4
    assert engine.clock == 144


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
    When waiting is as good as any move, the pump now makes none — nor
    grips a part in the chuck only to let go of it again."""
    from petri.runtime import Session, SessionConfig, _step_once

    session = Session(SessionConfig(list_scenarios(), "flip_cell"),
                      workflow="flip_cell_interlocks")
    fired = []
    for _ in range(60):
        before = len(session.engine.events)
        _step_once(session)
        fired += [e.payload["transition_id"] for e in list(session.engine.events)[before:]
                  if e.type == "transition_fired"]
    undone = {("clamp", "unclamp"), ("chuck.grip", "chuck.release")}
    assert not any(pair in undone for pair in zip(fired, fired[1:]))
    assert fired[:9] == ["pick", "open_door", "enter", "chuck.insert", "clamp", "chuck.release",
                         "leave", "close_door", "op1"]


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
    assert len(blocked[("close_door", rule)]) == 570
    assert len(blocked[("enter", rule)]) == 570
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


# --------------------------------------------------------------------------- #
# impossible: states the net itself must never reach                          #
# --------------------------------------------------------------------------- #

def test_an_impossible_state_the_net_reaches_fails_the_load() -> None:
    """A part loose in the open chuck is physics — a rule's job to forbid,
    not an interlock's — so declaring it impossible is refused, with an
    example state."""
    with pytest.raises(ValueError, match=r"impossible in_chuck, chuck_open: the net "
                                         r"reaches it in \d+ states, e.g. .*in_chuck"):
        _with(impossible=["in_chuck, chuck_open"])


def test_an_impossible_state_that_holds_is_reported_and_removes_nothing() -> None:
    checked = _with(impossible=["door_open, door_closed"])     # one door, one place
    assert "impossible door_open, door_closed: holds in every state" in checked.report()
    assert checked.summary()["impossible"] == ["door_open, door_closed"]
    assert len(checked.safe) == len(_with().safe)


def test_a_workflow_file_takes_impossible_states(tmp_path) -> None:
    path = tmp_path / "w.yaml"
    path.write_text("net: flip_cell\ndeliver: [output]\nimpossible: [\"door_open, door_closed\"]\n")
    assert load_workflow(path).impossible == ["door_open, door_closed"]


# --------------------------------------------------------------------------- #
# Batches: the fastest way to finish the parts left                           #
# --------------------------------------------------------------------------- #

def test_the_fastest_finish_of_a_batch(rhythm) -> None:
    """1 part 50 ticks, 2 parts 76, 4 parts 144, 8 parts 280 — per part
    closing on the endless rhythm's 34 as start-up and finish spread out."""
    assert [rhythm.finish_ticks(rhythm.start, n) for n in (1, 2, 4, 8)] == [50, 76, 144, 280]


def test_the_finish_tables_agree_with_a_plain_search(rhythm, safe) -> None:
    """A breadth-first search over (state, parts left) from the start finds
    the same fastest finish for a batch of 4 — no tables, no stepping down."""
    from collections import deque

    queue, seen = deque([(rhythm.start, 4, 0)]), {(rhythm.start, 4)}
    while queue:
        k, left, ticks = queue.popleft()
        if left == 0 and rhythm._finished(k):
            break
        for action, k2, _ in rhythm.steps[k]:
            picks = rhythm._picks(action)
            if picks and not left:
                continue
            nxt = (k2, left - picks)
            if nxt not in seen:
                seen.add(nxt)
                queue.append((k2, left - picks, ticks + 1))
    assert ticks == rhythm.finish_ticks(rhythm.start, 4) == 144


def test_a_batch_schedule_makes_every_part_in_the_fastest_time(rhythm) -> None:
    path = rhythm.batch(4)
    assert len(path) == 144
    assert sum(step[2] for _, step in path) == 4                     # 4 deliveries
    assert sum(rhythm._picks(step[0]) for _, step in path) == 4      # 4 picks


def test_a_batch_splits_into_lead_in_loop_and_lead_out(rhythm) -> None:
    """Twelve parts: a lead-in, a 68-tick loop of two parts four times, a
    lead-out."""
    sections = rhythm.batch_sections(12)
    assert [(name, repeats) for name, _, repeats in sections] == [
        ("lead-in", 1), ("loop", 4), ("lead-out", 1)]
    (_, lead_in, _), (_, loop, r), (_, lead_out, _) = sections
    assert len(loop) == 68
    assert len(lead_in) + r * len(loop) + len(lead_out) == len(rhythm.batch(12))


def test_a_short_batch_has_no_loop_to_show(rhythm) -> None:
    ((name, steps, repeats),) = rhythm.batch_sections(4)
    assert (name, repeats, len(steps)) == ("whole batch", 1, 144)


def test_the_batch_summary_shows_each_section_move_by_move(rhythm) -> None:
    summary = rhythm.batch_summary(12)
    assert (summary["parts"], summary["ticks"]) == (12, 416)
    assert [(s["name"], s["ticks"], s["repeats"]) for s in summary["sections"]] == [
        ("lead-in", 37, 1), ("loop", 68, 4), ("lead-out", 107, 1)]
    first = summary["sections"][0]["steps"][0]
    assert (first["tick"], first["move"]) == (0, "pick")
    assert first["example"]["description"].startswith("tick 0: pick raw part — ")


def test_the_report_and_the_api_carry_the_batch() -> None:
    import io
    from contextlib import redirect_stdout
    from fastapi.testclient import TestClient
    from petri.safety import main
    from petri.server import create_app

    out = io.StringIO()
    with redirect_stdout(out):
        main(["flip_cell_interlocks"])
    assert "a run of 4: 144 ticks" in out.getvalue()
    with TestClient(create_app(scenario="flip_cell", workflow="flip_cell_interlocks",
                               parts=12)) as c:
        batch = c.get("/api/safety").json()["batch"]
    assert (batch["parts"], batch["ticks"]) == (12, 416)
    assert [s["name"] for s in batch["sections"]] == ["lead-in", "loop", "lead-out"]


@pytest.mark.parametrize("parts", [4, 12])
def test_the_schedule_on_screen_is_exactly_what_the_pump_does(rhythm, parts) -> None:
    """One plan, one move per state, the same choice at runtime and on
    screen: stepping a real session fires the shown schedule move for move."""
    from petri.runtime import Session, SessionConfig, _step_once

    shown = [(t, step[0][0]) for t, (_, step) in enumerate(rhythm.batch(parts)) if step[0]]
    session = Session(SessionConfig(list_scenarios(), "flip_cell"),
                      workflow="flip_cell_interlocks", parts=parts)
    fired = []
    for tick in range(len(rhythm.batch(parts))):
        before = len(session.engine.events)
        _step_once(session)
        fired += [(tick, e.payload["transition_id"]) for e in list(session.engine.events)[before:]
                  if e.type == "transition_fired"]
    assert fired == shown


def test_a_runs_loop_runs_at_the_steady_rate(rhythm) -> None:
    """The loop in a run of twelve is as fast as the steady rhythm — one of
    the equally fast loops, not necessarily the one the rhythm names; only
    the run's own schedule is shown, so they cannot disagree on screen."""
    (_, _, _), (_, loop, repeats), _ = rhythm.batch_sections(12)
    delivered = sum(step[2] for _, _, step in loop)
    assert repeats >= 2
    assert Fraction(delivered, len(loop)) == rhythm.best
