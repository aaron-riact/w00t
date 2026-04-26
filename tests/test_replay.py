"""Tests for replay/scrubber via per-event history snapshots."""
from petri import PetriEngine, Token
from petri.builder import Flow


def test_history_frame_initial_marking():
    f = Flow()
    p = f.place("p"); q = f.place("q")
    t = f.transition("t")
    f.connect(p, t); f.connect(t, q)
    p.add(Token(kind="part"))
    eng = PetriEngine(f.build())

    initial = eng.history_frame(-1)
    assert len(initial["marking"]["p"]) == 1
    assert len(initial["marking"]["q"]) == 0


def test_history_frames_track_each_event():
    f = Flow()
    p = f.place("p"); q = f.place("q")
    t = f.transition("t")
    f.connect(p, t); f.connect(t, q)
    p.add(Token(kind="part"))
    eng = PetriEngine(f.build())

    eng.fire("t")
    eng.step()  # completes
    # 2 events: fired, completed
    assert len(eng.events) == 2

    fired_frame = eng.history_frame(0)
    assert len(fired_frame["marking"]["p"]) == 0
    assert len(fired_frame["marking"]["q"]) == 0
    assert len(fired_frame["instances"]) == 1
    assert fired_frame["instances"][0]["state"] == "running"

    done_frame = eng.history_frame(1)
    assert len(done_frame["marking"]["q"]) == 1
    assert done_frame["instances"][0]["state"] == "done"
