"""Tests for the petri-net core (tokens, net, engine, builder, scheduler)."""
from __future__ import annotations

import pytest

from petri import (
    Flow, PetriEngine, Phase, ResourcePool, ResourceToken, Token,
    FirstAvailable, RandomChoice, RoundRobin,
)


# --------------------------------------------------------------------------- #
# Builder + basic firing                                                      #
# --------------------------------------------------------------------------- #

def test_simple_flow_fires_and_completes():
    f = Flow("hello")
    src = f.place("src")
    dst = f.place("dst")
    move = f.transition("move")
    f.connect(src, move)
    f.connect(move, dst)
    src.add(Token(kind="part"))

    eng = PetriEngine(f.build())
    enabled = eng.enabled_transitions()
    assert [t.id for t, _ in enabled] == ["move"]

    inst = eng.fire("move")
    # Default phase is duration=1 → step once to complete.
    eng.step()
    assert inst.state.value == "done"
    assert len(dst.tokens) == 1
    assert len(src.tokens) == 0


def test_transition_not_enabled_when_input_empty():
    f = Flow()
    p = f.place("p")
    t = f.transition("t")
    f.connect(p, t)
    eng = PetriEngine(f.build())
    assert eng.enabled_transitions() == []
    with pytest.raises(RuntimeError):
        eng.fire("t")


# --------------------------------------------------------------------------- #
# Resource tokens                                                             #
# --------------------------------------------------------------------------- #

def test_resource_token_recycles_to_free_pool():
    f = Flow()
    parts = f.place("parts")
    held = f.place("held")
    robot_free = f.place("robot_free")
    pick = f.transition("pick")
    f.connect(parts, pick)
    f.connect(robot_free, pick)
    f.connect(pick, held)

    parts.add(Token(kind="part"))
    ResourcePool(robot_free, "robot").create(["R1"])

    eng = PetriEngine(f.build())
    eng.fire("pick")
    eng.step()
    assert len(held.tokens) == 1
    # Robot returned to its free pool
    assert len(robot_free.tokens) == 1
    assert isinstance(robot_free.tokens[0], ResourceToken)
    assert robot_free.tokens[0].resource_id == "R1"


def test_resource_contention_blocks_until_release():
    f = Flow()
    parts = f.place("parts")
    held = f.place("held")
    robot_free = f.place("robot_free")
    pick = f.transition("pick", phases=[Phase("run", duration=3)])
    f.connect(parts, pick)
    f.connect(robot_free, pick)
    f.connect(pick, held)

    parts.add(Token(kind="part", data={"label": "A"}))
    parts.add(Token(kind="part", data={"label": "B"}))
    ResourcePool(robot_free, "robot").create(["R1"])

    eng = PetriEngine(f.build())
    eng.fire("pick")  # consumes one part + the robot
    # Robot is now busy; second pick must NOT be enabled.
    assert eng.enabled_transitions() == []
    eng.step(); eng.step(); eng.step()
    # Robot back; second pick now enabled.
    assert any(t.id == "pick" for t, _ in eng.enabled_transitions())


# --------------------------------------------------------------------------- #
# Phased transitions                                                          #
# --------------------------------------------------------------------------- #

def test_phases_advance_per_tick_without_graph_explosion():
    f = Flow()
    src = f.place("src")
    dst = f.place("dst")
    grasp = f.transition("grasp", phases=[
        Phase("approach", duration=2),
        Phase("contact", duration=1),
        Phase("retreat", duration=2),
    ])
    f.connect(src, grasp)
    f.connect(grasp, dst)
    src.add(Token(kind="part"))

    eng = PetriEngine(f.build())
    inst = eng.fire("grasp")
    assert inst.phase_index == 0
    eng.step(); eng.step()
    assert inst.phase_index == 1  # advanced to contact
    eng.step()
    assert inst.phase_index == 2  # advanced to retreat
    eng.step(); eng.step()
    assert inst.state.value == "done"
    assert len(dst.tokens) == 1


# --------------------------------------------------------------------------- #
# Schedulers                                                                  #
# --------------------------------------------------------------------------- #

def test_round_robin_distributes_across_two_workers():
    """Two parallel transitions consuming from the same source should both fire
    when scheduled round-robin."""
    f = Flow()
    src = f.place("src")
    a = f.place("a")
    b = f.place("b")
    ta = f.transition("ta")
    tb = f.transition("tb")
    f.connect(src, ta); f.connect(ta, a)
    f.connect(src, tb); f.connect(tb, b)
    for _ in range(4):
        src.add(Token(kind="part"))

    eng = PetriEngine(f.build())
    sched = RoundRobin()
    fired = []
    for _ in range(4):
        choice = sched.choose(eng.enabled_transitions())
        assert choice is not None
        t, binding = choice
        eng.fire(t.id, [tok.id for tok in binding])
        eng.step()
        fired.append(t.id)
    # Both transitions should have fired at least once (fairness).
    assert "ta" in fired and "tb" in fired


def test_first_available_and_random_pick_some_choice():
    f = Flow()
    src = f.place("src")
    dst = f.place("dst")
    t = f.transition("go")
    f.connect(src, t); f.connect(t, dst)
    src.add(Token(kind="x"))
    eng = PetriEngine(f.build())

    assert FirstAvailable().choose(eng.enabled_transitions())[0].id == "go"
    assert RandomChoice(seed=0).choose(eng.enabled_transitions())[0].id == "go"


# --------------------------------------------------------------------------- #
# Event log                                                                   #
# --------------------------------------------------------------------------- #

def test_event_log_records_fire_complete():
    f = Flow()
    p = f.place("p")
    q = f.place("q")
    t = f.transition("t")
    f.connect(p, t); f.connect(t, q)
    p.add(Token())
    eng = PetriEngine(f.build())
    eng.fire("t")
    eng.step()
    types = [e.type for e in eng.events]
    assert types == ["transition_fired", "transition_completed"]
    assert eng.events[0].seq == 0 and eng.events[1].seq == 1
