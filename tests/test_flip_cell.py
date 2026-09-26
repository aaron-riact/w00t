"""The second cell, set up the whole way: physics net, rules, durations,
rhythm — flip_cell with flip_cell_interlocks.

The net is every move whose outcome it describes truly, its interlocks
included, as the equipment has them; the workflow checks the invariants
they guarantee and chooses among the moves left."""
from __future__ import annotations

import asyncio
from collections import Counter
from fractions import Fraction

import pytest

from petri.rhythm import Rhythm
from petri.safety import SafeSet, list_workflows, load_workflow
from petri.scenarios import list_scenarios

LOOSE_PART = "in_chuck, chuck_open"               # handovers both-closed
EMPTY_CHUCK = "!in_chuck, !chuck.both"            # nothing in the chuck, nor held there


@pytest.fixture(scope="module")
def safe():
    return load_workflow(list_workflows()["flip_cell_interlocks"])


@pytest.fixture(scope="module")
def rhythm(safe):
    return Rhythm(safe)


def _with(**rules):
    return SafeSet(list_scenarios()["flip_cell"], deliver=["output"], durations={}, **rules)


# --------------------------------------------------------------------------- #
# The interlocks in the net; the rules choose                                 #
# --------------------------------------------------------------------------- #

def test_the_net_makes_the_arm_in_a_shut_door_impossible(safe) -> None:
    """Checked, not assumed: the load fails if the physics can reach it."""
    assert safe.start in safe.safe
    report = safe.report()
    for line in ["2514 states the physics allows",
                 "impossible arm_in, door_closed: holds in every state",
                 "never in_chuck, chuck_open: removes 672 states",
                 "0 of them doomed only by the rules"]:
        assert line in report


def test_only_the_handover_style_is_left_to_the_rules(safe) -> None:
    """The door, the arm and the cycle start need no rule: the net will not
    make those moves. What the workflow blocks is its own choice — never
    loose in the chuck — and the one pick that would deadlock the cell."""
    rule = f"breaks never {LOOSE_PART}"
    assert set(safe.blocked()) == {("chuck.release", rule),     # into the open chuck
                                   ("unclamp", rule),           # before the gripper holds it
                                   ("pick", "dooms the cell")}  # both grippers full, chuck too


def test_never_cutting_with_the_arm_inside_follows_from_the_net(rhythm) -> None:
    """No rule says it. A cycle starts only with the door shut, the door does
    not close on the arm, and the arm passes only an open door — so in every
    reachable timed state where the machine cuts, the arm is outside and
    the door and chuck are shut; the controller, busy cutting, moves
    neither."""
    place = lambda k, pid: next((toks for p, toks in k[0] if p == pid), ())
    cutting = [k for k in rhythm.steps if any(run[0] in ("op1", "op2") for run in k[1])]
    assert cutting
    for k in cutting:
        assert not place(k, "arm_in") and not place(k, "door_open") and not place(k, "chuck_open")


def test_the_door_never_starts_to_close_while_the_arm_moves(rhythm) -> None:
    """The net reads the door rather than holding it, and the arm is in no
    place while it passes. That is safe because each pass takes one tick
    and a step starts one move, then ticks: a pass has landed before the
    next move can start, so no timed state has the arm between places.
    Make either pass slower and this fails."""
    assert rhythm.safe.ticks["enter"] == rhythm.safe.ticks["leave"] == 1
    assert not any({run[0] for run in k[1]} & {"enter", "leave"} for k in rhythm.steps)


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


def test_without_the_workflow_random_moves_are_safe_but_make_nothing(safe) -> None:
    """The net alone never puts the arm in a shut door, however it is
    driven. Random moves still release parts into the open chuck, loose —
    the choice the workflow's rule is there to make — and finish nothing."""
    from petri.engine import PetriEngine
    from petri.scenarios import load_scenario
    from petri.scheduler import RandomChoice

    engine = PetriEngine(load_scenario(safe.path), history=False)
    scheduler, seen = RandomChoice(0), Counter()
    for _ in range(600):
        choice = scheduler.choose(engine.enabled_transitions())
        if choice:
            t, consumed = choice
            engine.fire(t.id, [tok.id for tok in consumed])
        engine.tick()
        seen["crash"] += engine.holds("arm_in, door_closed")
        seen["loose"] += engine.holds(LOOSE_PART)
    assert seen["crash"] == 0
    assert seen["loose"] > 0
    assert engine.net.places["output"].tokens == []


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

# "Never clamp an empty chuck" — a move rule that bites in the flip cell.

@pytest.fixture(scope="module")
def unclamped():
    return _with(never=[LOOSE_PART], never_fire={"clamp": EMPTY_CHUCK})


def test_a_move_rule_bans_its_move_and_costs_nothing_here(unclamped, rhythm) -> None:
    assert f"never_fire clamp when {EMPTY_CHUCK}: bans it in 225 states" in unclamped.report()
    assert Rhythm(unclamped).best == rhythm.best


def test_the_runtime_verdict_names_the_move_rule(unclamped) -> None:
    from petri.engine import PetriEngine
    from petri.scenarios import load_scenario

    engine = PetriEngine(load_scenario(unclamped.path))
    ids = lambda tid: [tok.id for tok in engine.enabled_bindings(engine.net.transitions[tid])[0][0]]
    assert unclamped.verdict(engine, "clamp", ids("clamp")) == (
        f"would break never_fire clamp when {EMPTY_CHUCK}")
    for tid in ("pick", "open_door", "enter", "chuck.insert"):
        engine.fire(tid)
        while engine.instances:
            engine.tick()
    assert unclamped.verdict(engine, "clamp", ids("clamp")) is None     # a part to clamp on


def test_allow_is_never_fire_the_other_way_round(unclamped) -> None:
    """'Clamp only on a part' bans exactly what 'never clamp an empty chuck'
    does, and says it its own way."""
    allowed = _with(never=[LOOSE_PART], allow={"clamp": "in_chuck | chuck.both"})
    rule = "allow clamp only when in_chuck | chuck.both"
    assert allowed.banned == unclamped.banned
    assert f"{rule}: bans it in 225 states" in allowed.report()
    assert len(allowed.blocked()[("clamp", f"breaks {rule}")]) == 225
    (ban,) = allowed.summary()["bans"]
    assert (ban["kind"], ban["when"]) == ("allow", "in_chuck | chuck.both")


def test_a_move_takes_one_move_rule() -> None:
    with pytest.raises(ValueError, match=r"both name \['clamp'\]: give a move one rule"):
        _with(never_fire={"clamp": EMPTY_CHUCK}, allow={"clamp": "in_chuck"})


def test_move_rules_are_checked_at_load() -> None:
    with pytest.raises(ValueError, match=r"unknown transitions: \['slam_door'\]"):
        _with(never_fire={"slam_door": "arm_in"})
    with pytest.raises(ValueError, match=r"allow names unknown transitions: \['slam_door'\]"):
        _with(allow={"slam_door": "arm_in"})
    with pytest.raises(ValueError, match="unknown place 'arm_inside'"):
        _with(never_fire={"close_door": "arm_inside"})


def test_a_workflow_file_takes_move_rules(tmp_path) -> None:
    path = tmp_path / "w.yaml"
    path.write_text("net: flip_cell\ndeliver: [output]\n"
                    "never_fire:\n  close_door: arm_in\n"
                    "allow:\n  op1: door_closed\n")
    workflow = load_workflow(path)
    assert (workflow.bans, workflow.allows) == ({"close_door": "arm_in"}, {"op1": "door_closed"})


def test_the_summary_lists_move_rules_with_an_example(unclamped) -> None:
    (ban,) = unclamped.summary()["bans"]
    assert (ban["transition"], ban["kind"], ban["when"]) == ("clamp", "never_fire", EMPTY_CHUCK)
    assert ban["example"]["blocked"] == {"clamp": f"breaks never_fire clamp when {EMPTY_CHUCK}"}
    assert "chuck_open C" in ban["example"]["description"]


def test_a_move_rule_counts_the_states_where_it_bans_a_possible_move(unclamped) -> None:
    """Counted where the move could actually be made — as the blocked list
    counts it — not wherever the rule's condition happens to hold."""
    bans = {b["transition"]: b for b in unclamped.summary()["bans"]}
    blocked = unclamped.blocked()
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
    assert (first["tick"], first["move"], first["takes"]) == (0, "pick", 4)
    assert first["example"]["description"].startswith("tick 0: pick raw part — ")
    second = summary["sections"][0]["steps"][1]
    assert (second["tick"], second["example"]["tick"]) == (3, 3)   # the frame says its tick
    running = second["example"]["instances"]
    assert [(i["transition_id"], i["phase_name"]) for i in running] == [("pick", "pick")]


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


# --------------------------------------------------------------------------- #
# Why a move waits, as the Details panel shows it                             #
# --------------------------------------------------------------------------- #

def test_at_the_start_the_cut_waits_for_a_part_and_the_clamp():
    from petri.engine import PetriEngine
    from petri.scenarios import load_scenario
    eng = PetriEngine(load_scenario(list_scenarios()["flip_cell"]))
    needs = eng.snapshot()["needs"]
    assert "pick" not in needs                          # it can start: nothing to explain
    op1 = needs["op1"]
    assert op1["take"] == [{"place": "in_chuck", "met": False},
                           {"place": "cnc_idle", "met": True}]
    assert op1["when"] == [[{"term": "$part.state=raw", "met": None},
                            {"term": "$part.face=A", "met": None},
                            {"term": "door_closed", "met": True},
                            {"term": "chuck_closed", "met": False}]]
