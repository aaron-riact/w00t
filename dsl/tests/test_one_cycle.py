"""M1 pass criteria (see PLAN.md): the one_cycle flow runs correctly on
simulated time; events gate parallelism; locks release for machining;
claim/lock violations and wedges fail loudly."""

import pytest

from workcell.cells import demo
from workcell.kernel import (
    AwaitEvent, Flow, LockClaim, Prim, Reserve, Seq,
)
from workcell.sim import ClaimError, LockError, Sim, Wedged


def run_one_cycle():
    cell = demo.build_cell()
    sim = Sim(cell)
    sim.run([demo.one_cycle()])
    return cell, sim


def find(sim, path_fragment):
    hits = [r for r in sim.timeline if path_fragment in r.path]
    assert hits, f"no timeline record matching {path_fragment!r}"
    return hits


def test_completes_with_correct_marking():
    cell, sim = run_one_cycle()
    assert len(cell.parts_at("tray_raw")) == 11
    out = cell.parts_at("tray_out")
    assert sorted(p.type for p in out) == ["refA", "refB"]
    assert cell.parts_at("cnc.chuck") == []
    assert cell.parts_at("catcher") == []
    assert cell.parts_at("arm.g1") == []
    assert cell.parts_at("arm.g2") == []
    # the raw part was consumed by the rewrite, not teleported
    raw = next(p for p in cell.parts if p.id == "raw_00")
    assert raw.place is None
    # all locks free, no leftover claims
    assert sim.free_capacity("cnc.chuck") == 1
    assert sim.free_capacity("tray_out") == 22


def test_door_close_overlaps_retraction_but_never_precedes_clear():
    _, sim = run_one_cycle()
    for task in ("load", "unload"):
        retract = find(sim, f"{task}/par0/arm.moveL[retract_from_chuck]")[0]
        freespace = find(sim, f"{task}/par0/arm.moveJ[freespace]")[0]
        door = find(sim, f"{task}/par1/cnc.door_close")[0]
        # never before the arm is clear:
        assert door.start >= retract.end
        # but genuinely parallel with the rest of the retraction:
        assert door.start < freespace.end and door.end > freespace.start


def test_width_prep_overlaps_approach():
    _, sim = run_one_cycle()
    width = find(sim, "pick/par0/arm.set_width")[0]
    approach = find(sim, "pick/par1/arm.moveJ[above_tray]")[0]
    assert width.start < approach.end and approach.start < width.end


def test_arm_free_during_machining():
    _, sim = run_one_cycle()
    run = find(sim, "op1/cnc.run[OP1]")[0]
    releases = [e for e in sim.lock_log
                if e.lock == "arm.motion" and e.action == "release"]
    acquires = [e for e in sim.lock_log
                if e.lock == "arm.motion" and e.action == "acquire"]
    assert any(e.time <= run.start for e in releases)
    # no re-acquisition during the machining window
    assert all(not (run.start < e.time < run.end) for e in acquires)


def test_missing_chuck_claim_is_refused():
    cell = demo.build_cell()
    sim = Sim(cell)
    with pytest.raises(ClaimError, match="claimed destination"):
        sim.run([demo.one_cycle_missing_chuck_claim()])


def test_prim_without_lock_is_refused():
    cell = demo.build_cell()
    sim = Sim(cell)
    bad = Flow("no_lock", [
        Prim("arm.moveJ", 1.0, "anywhere", needs=("arm.motion",)),
    ])
    with pytest.raises(LockError, match="arm.motion"):
        sim.run([bad])


def test_unemitted_await_wedges():
    cell = demo.build_cell()
    sim = Sim(cell)
    stuck = Flow("stuck", [
        Reserve([LockClaim("arm.motion")]),
        Seq([AwaitEvent("never_happens")]),
    ])
    with pytest.raises(Wedged, match="awaiting events"):
        sim.run([stuck])


def test_parallelism_shortens_makespan():
    _, sim = run_one_cycle()
    serial = sum(r.end - r.start for r in sim.timeline)
    makespan = max(r.end for r in sim.timeline)
    assert makespan < serial
