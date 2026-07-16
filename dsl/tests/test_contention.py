"""M3 pass criteria: concurrent flows contend safely; a full output tray
shows up as backpressure at the chuck (not a wedge) and resolves when the
sink drains; a parkable staging buffer buys pipelining — and the sim
quantifies when it pays."""

from workcell.cells import demo
from workcell.check import check
from workcell.sim import Sim


def _run(flows, **cellkw):
    cell = demo.build_cell(**cellkw)
    sim = Sim(cell)
    sim.run(flows)
    return cell, sim


def _recs(sim, flow, frag):
    hits = [r for r in sim.timeline if r.flow == flow and frag in r.path]
    assert hits, f"no records for flow {flow} matching {frag!r}"
    return hits


def _makespan(sim):
    return max(r.end for r in sim.timeline)


# --- backpressure -------------------------------------------------------------

def test_full_tray_backpressures_at_chuck_and_resolves():
    # tray_out only fits A's two parts; B's finished part must wait in the
    # chuck until the (slow) operator carries A's parts away. No wedge.
    cell, sim = _run(
        [demo.one_cycle("A"), demo.one_cycle("B"), demo.drain("D", carry_dur=20.0)],
        tray_out_cap=2,
    )
    b_run = _recs(sim, "B", "cnc.run")[0]
    b_unload_start = min(r.start for r in _recs(sim, "B", "/unload/"))
    stall = b_unload_start - b_run.end
    assert stall > 10, f"expected a long parked wait in the chuck, got {stall}"
    assert len(cell.parts_at("shipped")) == 2
    assert sorted(p.type for p in cell.parts_at("tray_out")) == ["refA", "refB"]


def test_fast_drain_means_no_stall():
    # same cell, quick operator: the tray is emptied before B finishes
    # machining, so B's part never waits in the chuck.
    _, sim = _run(
        [demo.one_cycle("A"), demo.one_cycle("B"), demo.drain("D", carry_dur=1.0)],
        tray_out_cap=2,
    )
    b_run = _recs(sim, "B", "cnc.run")[0]
    b_unload_start = min(r.start for r in _recs(sim, "B", "/unload/"))
    assert b_unload_start - b_run.end < 1.0


# --- pipelining via the staging buffer ------------------------------------------

def test_staged_pick_overlaps_machining():
    # the whole point of the buffer: B reaches a parkable place without
    # needing the chuck, so B picks while A's part is in the machine.
    _, sim = _run([demo.one_cycle_staged("A"), demo.one_cycle_staged("B")])
    a_run = _recs(sim, "A", "cnc.run")[0]
    b_picks = _recs(sim, "B", "/pick/")
    assert any(r.start < a_run.end and r.end > a_run.start for r in b_picks), (
        "B's pick should overlap A's machining"
    )


def test_staging_pays_when_machining_hides_the_pick():
    # far tray (8s approach) + long machining (25s): B's pick+stage fits
    # inside A's machining window, so moving that travel off the critical
    # path outweighs the stage/unstage overhead.
    kw = dict(approach=8.0, machining=25.0)
    _, plain = _run([demo.one_cycle("A", **kw), demo.one_cycle("B", **kw)])
    _, staged = _run([demo.one_cycle_staged("A", **kw),
                      demo.one_cycle_staged("B", **kw)])
    assert _makespan(staged) < _makespan(plain), (
        f"staged {_makespan(staged)} vs plain {_makespan(plain)}"
    )


def test_staging_costs_when_machining_is_short():
    # short machining (8s) can't hide the far pick (10.3s), and stage/
    # unstage adds work to the arm — the bottleneck — so staging loses.
    # The sim quantifying this break-even is the point of M3. (If this
    # flips, update the finding in PLAN.md, don't delete the assert.)
    _, plain = _run([demo.one_cycle("A", approach=8.0),
                     demo.one_cycle("B", approach=8.0)])
    _, staged = _run([demo.one_cycle_staged("A", approach=8.0),
                      demo.one_cycle_staged("B", approach=8.0)])
    assert _makespan(staged) > _makespan(plain)


# --- the new flows are checker-clean -----------------------------------------

def test_new_flows_pass_static_checker():
    cell = demo.build_cell()
    for flow in [demo.one_cycle_staged(), demo.drain()]:
        report = check(cell, flow)
        assert report.ok, [str(v) for v in report.violations]
