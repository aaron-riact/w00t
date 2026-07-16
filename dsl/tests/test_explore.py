"""M5 pass criteria: the oracle property. Programs the static checker
accepts have no reachable wedged or violation state under ANY
interleaving, and all completions agree on the final marking. Programs
the checker rejects for rule-3 violations have real, reachable wedges.
Cross-flow lock cycles stall (safely parked) — the documented gap."""

import pytest

from workcell.cells import demo, vices
from workcell.check import check
from workcell.explore import explore
from workcell.kernel import Flow, LockClaim, Prim, Reserve

CORPUS = [
    ("one_cycle pair", demo.build_cell,
     lambda: [demo.one_cycle("A"), demo.one_cycle("B")]),
    ("two_ops flip", demo.build_cell, lambda: [demo.two_ops()]),
    ("staged pair", demo.build_cell,
     lambda: [demo.one_cycle_staged("A"), demo.one_cycle_staged("B")]),
    ("vice batch", lambda: vices.build_cell(2), lambda: [vices.vice_batch(2)]),
]


def test_accepted_corpus_never_wedges_and_is_confluent():
    for name, cellf, flowsf in CORPUS:
        for f in flowsf():
            assert check(cellf(), f).ok, name
        res = explore(cellf(), flowsf())
        assert res["wedged"] == 0, (name, res.witnesses.get("wedged"))
        assert res["violation"] == 0, (name, res.witnesses.get("violation"))
        assert res["stalled"] == 0, (name, res.witnesses.get("stalled"))
        assert res["completed"] >= 1
        # confluence: every interleaving ends in the same marking
        assert len(res.markings) == 1, name


def test_explorer_actually_explores():
    # two flows on disjoint resources: the reachable space must be the full
    # product of positions (~(n+1)^2), not a serialized corridor (~2n+1)
    def solo(name, lock, n=10):
        return Flow(name, [
            Reserve([LockClaim(lock)]),
            *[Prim(f"{lock}.op{i}", 1.0, needs=(lock,)) for i in range(n)],
        ])

    res = explore(demo.build_cell(),
                  [solo("f1", "arm.motion"), solo("f2", "cnc.use")])
    assert res.states > 100  # 12x12 grid, minus edges
    assert res["completed"] >= 1 and len(res.markings) == 1


def test_corpus_serialization_is_a_finding_not_a_bug():
    # the corpus flows' broad claims serialize execution hard: the whole
    # two-flow one_cycle state space is a few hundred states. Recorded so a
    # future claim-narrowing change that unlocks concurrency shows up here.
    res = explore(demo.build_cell(), [demo.one_cycle("A"), demo.one_cycle("B")])
    assert 100 < res.states < 2000


# --- backpressure without a drain: safe starvation, never a wedge -------------

def test_full_tray_stalls_parked_in_every_interleaving():
    res = explore(
        demo.build_cell(tray_out_cap=2),
        [demo.one_cycle("A"), demo.one_cycle("B")],
    )
    assert res["wedged"] == 0 and res["violation"] == 0
    assert res["stalled"] >= 1   # B waits forever for output slots...
    assert res["completed"] == 0  # ...in every schedule (no drain exists)


# --- cross-flow lock cycles: physically safe, and now caught by rule 4 ---------
# (the per-flow-blind stall case lives in test_lock_order.py, together with
# the check_program pass that rejects it)

def _lock_then_lock(name, first, second):
    return Flow(name, [
        Reserve([LockClaim(first)]),
        Prim(f"{first}.op", 1.0, needs=(first,)),
        Reserve([LockClaim(second)]),
        Prim(f"{second}.op", 1.0, needs=(second,)),
    ])


# --- rule-3 violation has a REAL reachable wedge --------------------------------

def test_wedge_reachable_exactly_when_checker_rejects():
    cell = demo.build_cell()
    culprit = demo.pick_then_reserve()  # holds a part mid-air, then blocks
    rival = _lock_then_lock("rival", "cnc.use", "arm.motion")
    assert not check(cell, culprit).ok  # checker rejects the culprit
    assert check(cell, rival).ok
    res = explore(demo.build_cell(), [culprit, rival])
    assert res["wedged"] >= 1, "the physically-jammed schedule must be reachable"
    assert res["completed"] >= 1  # lucky schedules exist — which is the trap
    trace = res.witnesses["wedged"]
    assert any("pick" in t for t in trace)


# --- seeded claim bug surfaces as a violation, not silence ----------------------

def test_missing_claim_is_a_violation_terminal():
    res = explore(demo.build_cell(), [demo.one_cycle_missing_chuck_claim()])
    assert res["violation"] >= 1
    assert res["completed"] == 0
