"""M2 pass criteria: good flows pass the static checker with the expected
place classification; each seeded bug is rejected with a pointable reason;
the flip flow works at runtime under lease semantics."""

import pytest

from workcell.cells import demo
from workcell.check import check, classify, render
from workcell.sim import ClaimError, Sim


def _check(flow):
    return check(demo.build_cell(), flow)


def _msgs(report):
    return [str(v) for v in report.violations]


# --- good flows -------------------------------------------------------------

def test_one_cycle_passes():
    report = _check(demo.one_cycle())
    assert report.ok, _msgs(report)
    assert len(report.segments) == 2  # one per reserve


def test_two_ops_passes():
    report = _check(demo.two_ops())
    assert report.ok, _msgs(report)


def test_two_ops_runs_to_completion():
    cell = demo.build_cell()
    Sim(cell).run([demo.two_ops()])
    assert [p.type for p in cell.parts_at("tray_out")] == ["refF"]
    assert cell.parts_at("cnc.chuck") == []
    assert cell.parts_at("arm.g1") == [] and cell.parts_at("arm.g2") == []


# --- classification ---------------------------------------------------------

def test_classification():
    reports = [_check(demo.one_cycle()), _check(demo.two_ops())]
    roles = classify(reports)
    grippers = roles[("arm.g1", "arm.g2")]
    assert grippers.startswith("SHARED")
    assert roles[("cnc.chuck",)].startswith("pipeline")
    assert roles[("catcher",)].startswith("pipeline")
    assert roles[("tray_out",)] == "sink"
    assert roles[("tray_raw",)] == "source"


def test_two_ops_chuck_is_single_scope():
    # three chuck visits (load, flip return, implicit rewrite reuse) under
    # ONE continuously-held lease: still a single claim scope
    report = _check(demo.two_ops())
    assert report.scopes[("cnc.chuck",)] == {1}


# --- seeded bugs -------------------------------------------------------------

def test_missing_chuck_claim_rejected():
    report = _check(demo.one_cycle_missing_chuck_claim())
    assert not report.ok
    assert any("claimed destination" in m and "load" in m for m in _msgs(report))


def test_release_chuck_early_rejected():
    report = _check(demo.two_ops("two_ops_bad", release_chuck_early=True))
    assert not report.ok
    assert any(
        "claimed destination" in m and "flip" in m and "released" in m
        for m in _msgs(report)
    )


def test_release_chuck_early_also_fails_at_runtime():
    with pytest.raises(ClaimError, match="released"):
        Sim(demo.build_cell()).run(
            [demo.two_ops("two_ops_bad", release_chuck_early=True)]
        )


def test_reserve_while_mid_air_rejected():
    report = _check(demo.pick_then_reserve())
    assert not report.ok
    assert any("non-parkable" in m and "arm.g1|arm.g2" in m for m in _msgs(report))


def test_reserve_while_mid_air_runs_fine_uncontended():
    # runtime gets lucky here — which is exactly why the static check exists
    Sim(demo.build_cell()).run([demo.pick_then_reserve()])


def test_await_without_emit_rejected():
    report = _check(demo.await_without_emit())
    assert not report.ok
    assert any("no emitter" in m and "lonely" in m for m in _msgs(report))


def test_missing_lock_rejected():
    from workcell.kernel import Flow, Prim
    report = _check(Flow("no_lock", [
        Prim("arm.moveJ", 1.0, "anywhere", needs=("arm.motion",)),
    ]))
    assert not report.ok
    assert any("needs lock 'arm.motion'" in m for m in _msgs(report))


# --- the report renders -------------------------------------------------------

def test_render_smoke():
    cell = demo.build_cell()
    text = render(cell, [check(cell, demo.one_cycle())])
    assert "segment 1" in text and "segment 2" in text
    assert "claim 'c'" in text
    assert "SHARED" in text
