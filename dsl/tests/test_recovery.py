"""M4 pass criteria: kill execution at EVERY journal boundary, reboot,
reconstruct, resolve ambiguity (sensor or scripted question), resume, and
reach exactly the golden final marking — for every crash point, and for
both physical outcomes of any in-flight transfer."""

from workcell.cells import demo
from workcell.recovery import recover
from workcell.sim import Sim


def _snapshot(cell):
    return sorted((p.id, p.type, p.place) for p in cell.parts)


def _dones(entries):
    return {(e.flow, e.sid) for e in entries if e.kind == "done"}


def _inflight_transfers(entries):
    done = _dones(entries)
    return [
        e for e in entries
        if e.kind == "intent" and e.op in ("move", "rewrite")
        and (e.flow, e.sid) not in done
    ]


def crash_everywhere(factories, cell_factory=None, **cellkw):
    """Golden run once; then for every journal prefix (and both ground
    truths of any in-flight transfer) recover + resume and compare final
    markings. Returns stats for meta-assertions."""
    make_cell = cell_factory or (lambda: demo.build_cell(**cellkw))
    golden_cell = make_cell()
    golden_sim = Sim(golden_cell)
    golden_sim.run([f() for f in factories])
    golden = _snapshot(golden_cell)
    journal = golden_sim.journal

    stats = {"scenarios": 0, "questions": 0, "sensed": 0}
    for k in range(1, len(journal) + 1):
        prefix = journal[:k]
        transfers = _inflight_transfers(prefix)
        # transfers are journaled atomically with their intent, so at most
        # the final prefix entry can be an unresolved transfer
        assert len(transfers) <= 1, f"k={k}"
        coins = (False, True) if transfers else (None,)
        for coin in coins:
            cell = make_cell()
            sensed_reads = []

            def ask(q, _c=coin):
                return _c

            def sense(e, _c=coin):
                sensed_reads.append(e)
                return _c

            completed, questions = recover(prefix, cell, ask, sense)
            sim = Sim(cell)
            sim.run([f() for f in factories], journal=completed)
            assert _snapshot(cell) == golden, (
                f"crash at entry {k} ({journal[k-1].kind}/{journal[k-1].op}) "
                f"coin={coin}: wrong final marking"
            )
            stats["scenarios"] += 1
            stats["questions"] += len(questions)
            stats["sensed"] += len(sensed_reads)
    return stats


# --- the matrices ------------------------------------------------------------

def test_every_crash_point_recovers_one_cycle_pair():
    stats = crash_everywhere(
        [lambda: demo.one_cycle("A"), lambda: demo.one_cycle("B")]
    )
    assert stats["scenarios"] > 150
    assert stats["questions"] > 0  # some crash points needed a human


def test_every_crash_point_recovers_two_ops_flip():
    crash_everywhere([demo.two_ops])


def test_every_crash_point_recovers_staged_pair():
    crash_everywhere(
        [lambda: demo.one_cycle_staged("A"), lambda: demo.one_cycle_staged("B")]
    )


# --- sensed vs latent ----------------------------------------------------------

def test_chuck_sensor_reduces_questions():
    latent = crash_everywhere([demo.one_cycle])
    sensed = crash_everywhere([demo.one_cycle], chuck_sensed=True)
    assert sensed["questions"] < latent["questions"]
    assert sensed["sensed"] > 0
    assert latent["sensed"] == 0


# --- question content -----------------------------------------------------------

def _golden_journal(factory):
    sim = Sim(demo.build_cell())
    sim.run([factory()])
    return sim.journal


def test_gripper_question_reads_like_the_design_doc():
    journal = _golden_journal(demo.one_cycle)
    k = next(
        i + 1 for i, e in enumerate(journal)
        if e.kind == "intent" and e.op == "move" and e.data["src"] == "tray_raw"
    )
    asked = []
    cell = demo.build_cell()
    recover(journal[:k], cell, lambda q: asked.append(q) or False, lambda e: False)
    (q,) = asked
    assert q.part == "raw_00"
    assert "still at tray_raw" in q.options[0]
    assert q.options[1].startswith("at arm.g")


def test_machining_question_offers_part_stages():
    journal = _golden_journal(demo.one_cycle)
    k = next(
        i + 1 for i, e in enumerate(journal)
        if e.kind == "intent" and e.op == "rewrite"
    )
    asked = []
    cell = demo.build_cell()
    recover(journal[:k], cell, lambda q: asked.append(q) or True, lambda e: True)
    (q,) = asked
    assert "unprocessed raw_00" in q.text
    assert "refA" in q.text and "refB" in q.text
    assert q.options == ["unprocessed", "processed"]
