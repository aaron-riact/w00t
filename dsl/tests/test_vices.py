"""The dual-vice CNC-tending scenario: vices as carrier parts with berth
claims. Expressiveness check — the same validation stack (checker, sim,
crash matrix) must accept the good batch and reject the seeded bug."""

import pytest

from tests.test_recovery import crash_everywhere
from workcell.cells import vices
from workcell.check import check
from workcell.sim import ClaimError, Sim


def test_batch_passes_static_checker():
    report = check(vices.build_cell(3), vices.vice_batch(3))
    assert report.ok, [str(v) for v in report.violations]


def test_missing_berth_claims_rejected():
    report = check(vices.build_cell(3), vices.vice_batch(3, with_berths=False))
    assert not report.ok
    # putting a vice back into the machine has no claimed destination
    assert any("vA.berth" in str(v) for v in report.violations)


def test_batch_runs_to_completion():
    cell = vices.build_cell(3)
    Sim(cell).run([vices.vice_batch(3)])
    assert sorted(p.type for p in cell.parts_at("dropoff")) == ["fin"] * 3
    assert cell.parts_at("infeed") == []
    # vices are back in their machine berths, empty
    assert [p.id for p in cell.parts_at("cnc.A")] == ["vice_A"]
    assert [p.id for p in cell.parts_at("cnc.B")] == ["vice_B"]
    assert cell.parts_at("vice_A") == [] and cell.parts_at("vice_B") == []
    assert cell.parts_at("torque") == [] and cell.parts_at("arm.fork") == []


def test_contents_ride_along_with_the_vice():
    # mid-run sanity: while a raw part sits in vice A, the vice's journey
    # torque -> fork -> cnc.A never generates a move entry for the part;
    # its place stays "vice_A" throughout.
    cell = vices.build_cell(1)
    sim = Sim(cell)
    sim.run([vices.vice_batch(1)])
    part_moves = [
        e for e in sim.journal
        if e.kind == "done" and e.op == "move" and e.data["part"] == "raw_0"
    ]
    # the raw part itself moved exactly twice: infeed -> gripper -> vice
    assert [m.data["dst_place"] for m in part_moves] == ["arm.g2", "vice_A"]


def test_missing_berth_also_fails_at_runtime():
    with pytest.raises(ClaimError, match="vA.berth"):
        Sim(vices.build_cell(3)).run([vices.vice_batch(3, with_berths=False)])


def test_every_crash_point_recovers():
    stats = crash_everywhere(
        [lambda: vices.vice_batch(2)],
        cell_factory=lambda: vices.build_cell(2),
    )
    assert stats["scenarios"] > 200
    assert stats["questions"] > 0
