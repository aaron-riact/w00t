"""Rule 4: the whole-program wait-cycle check, certified by the oracle in
both directions — programs it rejects have a reachable stall, programs it
accepts have none."""

from workcell.cells import demo, vices
from workcell.check import check_program
from workcell.explore import explore
from workcell.kernel import Flow, LockClaim, Prim, Reserve, SlotClaim


def _lock_then_lock(name, first, second):
    return Flow(name, [
        Reserve([LockClaim(first)]),
        Prim(f"{first}.op", 1.0, needs=(first,)),
        Reserve([LockClaim(second)]),
        Prim(f"{second}.op", 1.0, needs=(second,)),
    ])


def _gripper_then_gripper(name):
    return Flow(name, [
        Reserve([SlotClaim("ga", ("arm.g1", "arm.g2"))]),
        Prim("noop1", 1.0),
        Reserve([SlotClaim("gb", ("arm.g1", "arm.g2"))]),
        Prim("noop2", 1.0),
    ])


# --- the corpus stays clean ---------------------------------------------------

def test_corpus_combinations_pass():
    combos = [
        (demo.build_cell(), [demo.one_cycle("A"), demo.one_cycle("B")]),
        (demo.build_cell(),
         [demo.one_cycle_staged("A"), demo.one_cycle_staged("B")]),
        (demo.build_cell(), [demo.one_cycle("A"), demo.two_ops("T")]),
        (demo.build_cell(),
         [demo.one_cycle("A"), demo.one_cycle("B"), demo.drain("D")]),
        (vices.build_cell(2), [vices.vice_batch(2)]),
    ]
    for cell, flows in combos:
        report = check_program(cell, flows)
        assert report.ok, [str(v) for v in report.violations]


# --- opposite lock orders: rejected, and the stall is real ---------------------

def test_opposite_lock_orders_rejected_and_stall_is_real():
    f1 = _lock_then_lock("f1", "arm.motion", "cnc.use")
    f2 = _lock_then_lock("f2", "cnc.use", "arm.motion")
    report = check_program(demo.build_cell(), [f1, f2])
    assert all(r.ok for r in report.flow_reports)  # per-flow rules are blind
    assert not report.ok
    (v,) = report.violations
    assert "wait cycle" in v.msg
    assert "lock:arm.motion" in v.msg and "lock:cnc.use" in v.msg
    # oracle agreement: the rejected program really can stall
    res = explore(demo.build_cell(), [f1, f2])
    assert res["stalled"] >= 1


def test_consistent_lock_order_accepted_and_stall_free():
    f1 = _lock_then_lock("f1", "arm.motion", "cnc.use")
    f3 = _lock_then_lock("f3", "arm.motion", "cnc.use")
    assert check_program(demo.build_cell(), [f1, f3]).ok
    res = explore(demo.build_cell(), [f1, f3])
    assert res["stalled"] == 0 and res["wedged"] == 0
    assert res["completed"] >= 1


# --- self-starvation on a multi-unit group ------------------------------------

def test_incremental_gripper_grab_detected():
    # each clone takes one gripper, then wants a second: with two clones
    # and two grippers there is a schedule where both hold one and starve.
    # This is a self-loop on the gripper group spanning two instances.
    f1, f2 = _gripper_then_gripper("gf1"), _gripper_then_gripper("gf2")
    report = check_program(demo.build_cell(), [f1, f2])
    assert not report.ok
    res = explore(demo.build_cell(), [f1, f2])
    assert res["stalled"] >= 1 and res["completed"] >= 1


def test_single_instance_self_loop_is_fine():
    # alone, the same flow is just sequential with itself — accepted, and
    # the oracle confirms every schedule completes.
    f = _gripper_then_gripper("solo")
    assert check_program(demo.build_cell(), [f]).ok
    res = explore(demo.build_cell(), [f])
    assert res["stalled"] == 0 and res["completed"] >= 1