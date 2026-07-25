"""Tests for the petri-net core (declarative arcs, composite tokens, engine)."""
from __future__ import annotations

import pytest

from petri import (
    Flow, InputArc, OutputArc, PetriEngine, Phase, Ref, ResourcePool,
    ResourceToken, Token, Transition,
    FirstAvailable, RandomChoice, RoundRobin,
    consume, emit, emit_pack, pack,
)


# --------------------------------------------------------------------------- #
# Builder + basic firing                                                      #
# --------------------------------------------------------------------------- #

def test_simple_flow_fires_and_completes() -> None:
    f = Flow("hello")
    f.place("src"); f.place("dst")
    f.transition(
        "move",
        consume=[consume("src", "x")],
        produce=[emit("dst", "x")],
    )
    f.net.places["src"].add(Token(kind="part"))

    eng = PetriEngine(f.build())
    enabled = eng.enabled_transitions()
    assert [t.id for t, _ in enabled] == ["move"]

    inst = eng.fire("move")
    eng.tick()
    assert inst.state.value == "done"
    assert len(f.net.places["dst"].tokens) == 1
    assert len(f.net.places["src"].tokens) == 0


def test_transition_not_enabled_when_input_empty() -> None:
    f = Flow()
    f.place("p")
    f.place("q")
    f.transition("t", consume=[consume("p", "x")], produce=[emit("q", "x")])
    eng = PetriEngine(f.build())
    assert eng.enabled_transitions() == []
    with pytest.raises(RuntimeError):
        eng.fire("t")


def test_validation_rejects_unbound_output() -> None:
    f = Flow()
    f.place("p"); f.place("q")
    with pytest.raises(ValueError, match="not bound"):
        f.transition("t", consume=[consume("p", "x")], produce=[emit("q", "y")])


# --------------------------------------------------------------------------- #
# Composite tokens                                                            #
# --------------------------------------------------------------------------- #

def test_pack_then_unpack_through_transitions() -> None:
    f = Flow()
    f.place("raw"); f.place("free"); f.place("held"); f.place("done")

    f.transition(
        "pick",
        consume=[consume("raw", "part"), consume("free", "robot")],
        produce=[emit_pack("held", ["part", "robot"])],
    )
    f.transition(
        "drop",
        consume=[consume("held", "h", unpack=("part", "robot"))],
        produce=[emit("done", "part"), emit("free", "robot", is_return=True)],
    )

    f.net.places["raw"].add(Token(kind="part"))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])

    eng = PetriEngine(f.build())
    eng.fire("pick"); eng.tick()
    assert len(f.net.places["held"].tokens) == 1
    held = f.net.places["held"].tokens[0]
    assert held.is_composite
    assert "part" in held.parts and "robot" in held.parts

    eng.fire("drop"); eng.tick()
    assert len(f.net.places["done"].tokens) == 1
    assert not f.net.places["done"].tokens[0].is_composite
    # robot returned to its free pool
    assert any(isinstance(t, ResourceToken) for t in f.net.places["free"].tokens)


def test_unpack_requires_matching_composite() -> None:
    """An input arc with `unpack` won't bind to a non-composite token."""
    f = Flow()
    f.place("p"); f.place("q")
    f.transition(
        "t",
        consume=[consume("p", "x", unpack=("part", "robot"))],
        produce=[emit("q", "part")],
    )
    f.net.places["p"].add(Token(kind="not-composite"))
    eng = PetriEngine(f.build())
    assert eng.enabled_transitions() == []


# --------------------------------------------------------------------------- #
# Resource semantics                                                          #
# --------------------------------------------------------------------------- #

def test_robot_is_unavailable_while_holding_a_part() -> None:
    """Two parts; one robot. After pick, the robot is INSIDE the held composite,
    so it's not in the free pool — second pick can't fire."""
    f = Flow()
    f.place("raw"); f.place("free"); f.place("held")
    f.transition(
        "pick",
        consume=[consume("raw", "p"), consume("free", "r")],
        produce=[emit_pack("held", ["p", "r"])],
        phases=[Phase("grasp", duration=2)],
    )
    f.net.places["raw"].add(Token(kind="part", data={"label": "A"}))
    f.net.places["raw"].add(Token(kind="part", data={"label": "B"}))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])

    eng = PetriEngine(f.build())
    eng.fire("pick")
    assert eng.enabled_transitions() == []  # no robot left
    eng.tick(); eng.tick()                  # complete pick
    # Still nothing enables `pick` because the robot is now packed in `held`.
    assert eng.enabled_transitions() == []


# --------------------------------------------------------------------------- #
# Phases                                                                      #
# --------------------------------------------------------------------------- #

def test_phases_advance_per_tick() -> None:
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "grasp",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        phases=[Phase("approach", 2), Phase("contact", 1), Phase("retreat", 2)],
    )
    f.net.places["a"].add(Token())

    eng = PetriEngine(f.build())
    inst = eng.fire("grasp")
    assert inst.phase_index == 0
    eng.tick(); eng.tick(); assert inst.phase_index == 1
    eng.tick();              assert inst.phase_index == 2
    eng.tick(); eng.tick()
    assert inst.state.value == "done"
    assert len(f.net.places["b"].tokens) == 1


def test_instance_snapshot_exposes_total_progress() -> None:
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "wash",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        phases=[Phase("soak", 3), Phase("rinse", 3)],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())

    inst = eng.fire("wash")
    eng.tick(); eng.tick(); eng.tick()

    snap = inst.to_dict(f.net.transitions["wash"])
    assert snap["phase_index"] == 1
    assert snap["phase_elapsed"] == 0
    assert snap["phase_duration"] == 3
    assert snap["total_elapsed"] == 3
    assert snap["total_duration"] == 6


def test_overlapping_instances_complete_independently() -> None:
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "wash",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        phases=[Phase("soak", 3), Phase("rinse", 3)],
    )
    for label in ("P1", "P2", "P3"):
        f.net.places["a"].add(Token(kind="part").with_data(label=label))
    eng = PetriEngine(f.build())

    for _ in range(3):
        eng.fire("wash")
        eng.tick()
    for _ in range(3):
        eng.tick()
    assert [(t.data["label"], t.age) for t in f.net.places["b"].tokens] == [("P1", 0)]

    eng.tick()
    assert [(t.data["label"], t.age) for t in f.net.places["b"].tokens] == [("P1", 1), ("P2", 0)]

    eng.tick()
    assert [(t.data["label"], t.age) for t in f.net.places["b"].tokens] == [
        ("P1", 2), ("P2", 1), ("P3", 0),
    ]


def test_manual_phase_blocks_until_complete_phase_call() -> None:
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        phases=[Phase("rough", 1), Phase("confirm", manual=True), Phase("done", 1)],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("machine")
    eng.tick()                          # rough complete → enter manual
    assert inst.phase_index == 1
    for _ in range(20):
        eng.tick()                      # ticks do nothing — manual gate
    assert inst.phase_index == 1
    eng.complete_phase(inst.id)         # operator confirms
    assert inst.phase_index == 2
    eng.tick()
    assert inst.state.value == "done"


def test_resource_gating_pauses_running_instance() -> None:
    f = Flow()
    f.place("a"); f.place("b"); f.place("free")
    f.transition(
        "use",
        consume=[consume("a", "x"), consume("free", "r")],
        produce=[emit("b", "x"), emit("free", "r", is_return=True)],
        phases=[Phase("run", duration=2)],
    )
    f.net.places["a"].add(Token())
    ResourcePool(f.net.places["free"], "cnc").create(["CNC_A"])
    eng = PetriEngine(f.build())
    eng.set_manual_resource("CNC_A", True)
    inst = eng.fire("use")
    for _ in range(20):
        eng.tick()
    assert inst.state.value == "running"   # blocked by manual gate
    eng.set_manual_resource("CNC_A", False)
    eng.tick(); eng.tick()
    assert inst.state.value == "done"


def test_resource_gating_works_through_composite() -> None:
    """Resource gating must also block transitions that consume the
    ResourceToken inside a composite *without* unpacking it.

    Previously `_is_resource_gated` only checked top-level binding
    values, so a token buried inside a composite was invisible and the
    transition would auto-advance despite the gate.
    """
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "process",
        consume=[consume("a", "held")],
        produce=[emit("b", "held")],
        phases=[Phase("run", duration=10)],
    )
    # Build a composite with a ResourceToken inside, no unpack on consume.
    part = Token(kind="part")
    robot = ResourceToken(resource_type="robot", resource_id="R1")
    composite = pack({"part": part, "robot": robot})
    f.net.places["a"].add(composite)

    eng = PetriEngine(f.build())
    eng.set_manual_resource("R1", True)
    inst = eng.fire("process")

    # Should be stuck — R1 is gated and lives inside the composite.
    for _ in range(20):
        eng.tick()
    assert inst.state.value == "running"

    eng.set_manual_resource("R1", False)
    for _ in range(10):
        eng.tick()
    assert inst.state.value == "done"


# --------------------------------------------------------------------------- #
# Schedulers                                                                  #
# --------------------------------------------------------------------------- #

def test_round_robin_distributes_across_two_workers() -> None:
    f = Flow()
    f.place("src"); f.place("a"); f.place("b")
    f.transition("ta", consume=[consume("src", "x")], produce=[emit("a", "x")])
    f.transition("tb", consume=[consume("src", "x")], produce=[emit("b", "x")])
    for _ in range(4):
        f.net.places["src"].add(Token())

    eng = PetriEngine(f.build())
    sched = RoundRobin()
    fired: list[str] = []
    for _ in range(4):
        choice = sched.choose(eng.enabled_transitions())
        assert choice is not None
        t, binding = choice
        eng.fire(t.id, [tok.id for tok in binding])
        eng.tick()
        fired.append(t.id)
    assert "ta" in fired and "tb" in fired


def test_first_and_random_pick_some_choice() -> None:
    f = Flow()
    f.place("p"); f.place("q")
    f.transition("go", consume=[consume("p", "x")], produce=[emit("q", "x")])
    f.net.places["p"].add(Token())
    eng = PetriEngine(f.build())
    assert FirstAvailable().choose(eng.enabled_transitions())[0].id == "go"
    assert RandomChoice(seed=0).choose(eng.enabled_transitions())[0].id == "go"


# --------------------------------------------------------------------------- #
# Event log + history                                                         #
# --------------------------------------------------------------------------- #

def test_event_log_records_fire_complete() -> None:
    f = Flow()
    f.place("p"); f.place("q")
    f.transition("t", consume=[consume("p", "x")], produce=[emit("q", "x")])
    f.net.places["p"].add(Token())
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    assert [e.type for e in eng.events] == ["transition_fired", "transition_completed"]


def test_history_frames_track_each_event() -> None:
    f = Flow()
    f.place("p"); f.place("q")
    f.transition("t", consume=[consume("p", "x")], produce=[emit("q", "x")])
    f.net.places["p"].add(Token())
    eng = PetriEngine(f.build())
    initial = eng.history_frame(-1)
    assert len(initial["marking"]["p"]) == 1

    eng.fire("t"); eng.tick()
    fired = eng.history_frame(0)
    assert len(fired["marking"]["p"]) == 0 and len(fired["marking"]["q"]) == 0
    done = eng.history_frame(1)
    assert len(done["marking"]["q"]) == 1


# --------------------------------------------------------------------------- #
# Layout overrides                                                            #
# --------------------------------------------------------------------------- #

def test_with_layout_returns_modified_copy() -> None:
    f = Flow()
    f.place("p", x=10, y=20)
    f.transition("t", consume=[consume("p", "x")], produce=[])
    f.transition; f.place("q") if False else None
    net = f.build()
    moved = net.with_layout({"p": {"x": 99, "y": 100}})
    assert moved.places["p"].layout.x == 99
    assert net.places["p"].layout.x == 10  # original untouched


# --------------------------------------------------------------------------- #
# Token aging — frozen-token semantics                                        #
# --------------------------------------------------------------------------- #

def test_token_age_defaults_to_zero_and_serializes() -> None:
    t = Token(kind="part")
    assert t.age == 0
    assert t.to_dict()["age"] == 0


def test_aged_by_returns_new_instance_with_advanced_age() -> None:
    a = Token(kind="part")
    b = a.aged_by(3)
    assert a.age == 0          # original unchanged (frozen)
    assert b.age == 3
    assert b.id == a.id        # identity preserved
    assert b is not a


def test_at_age_zero_resets_age() -> None:
    aged = Token(kind="part").aged_by(7)
    fresh = aged.at_age_zero()
    assert fresh.age == 0
    assert fresh.id == aged.id
    # No-op when already zero (returns same instance, cheap fast-path).
    assert fresh.at_age_zero() is fresh


# --------------------------------------------------------------------------- #
# Arc guards (output-routing predicates)                                      #
# --------------------------------------------------------------------------- #

def test_guard_routes_output_to_matching_place() -> None:
    """A transition with two guarded output arcs routes the token to the
    place whose guard matches the resource_id in the binding."""
    f = Flow()
    f.place("src")
    f.place("dest_a")
    f.place("dest_b")
    f.net.add_transition(Transition(
        id="route",
        consume=[InputArc(place="src", bind="x")],
        produce=[
            OutputArc(place="dest_a", expr=Ref("x"), guard="CNC_A"),
            OutputArc(place="dest_b", expr=Ref("x"), guard="CNC_B"),
        ],
        phases=[Phase("run", 1)],
    ))
    tok = ResourceToken(resource_type="cnc", resource_id="CNC_A")
    f.net.places["src"].add(tok)

    eng = PetriEngine(f.build())
    eng.fire("route")
    eng.tick()

    assert len(f.net.places["dest_a"].tokens) == 1
    assert len(f.net.places["dest_b"].tokens) == 0
    assert f.net.places["dest_a"].tokens[0].id == tok.id


def test_guard_skips_non_matching_arc() -> None:
    """When no token in the binding matches a guard, that arc does not fire."""
    f = Flow()
    f.place("src")
    f.place("dest_a")
    f.place("dest_b")
    f.net.add_transition(Transition(
        id="route",
        consume=[InputArc(place="src", bind="x")],
        produce=[
            OutputArc(place="dest_a", expr=Ref("x"), guard="CNC_A"),
            OutputArc(place="dest_b", expr=Ref("x"), guard="CNC_B"),
        ],
        phases=[Phase("run", 1)],
    ))
    f.net.places["src"].add(Token(kind="part"))

    eng = PetriEngine(f.build())
    eng.fire("route")
    eng.tick()

    assert len(f.net.places["dest_a"].tokens) == 0
    assert len(f.net.places["dest_b"].tokens) == 0


def test_guards_with_composite_binding_check_parts() -> None:
    """A guarded output arc can match a ResourceToken buried inside a
    composite that was consumed (and bound) without unpacking."""
    f = Flow()
    f.place("src")
    f.place("dest_a")
    f.place("dest_b")
    f.transition(
        "route",
        consume=[consume("src", "held")],
        produce=[
            OutputArc(place="dest_a", expr=Ref("held"), guard="CNC_A"),
            OutputArc(place="dest_b", expr=Ref("held"), guard="CNC_B"),
        ],
        phases=[Phase("run", 1)],
    )
    part = Token(kind="part")
    cnc = ResourceToken(resource_type="cnc", resource_id="CNC_B")
    composite = pack({"part": part, "cnc": cnc})
    f.net.places["src"].add(composite)

    eng = PetriEngine(f.build())
    eng.fire("route")
    eng.tick()

    assert len(f.net.places["dest_a"].tokens) == 0
    assert len(f.net.places["dest_b"].tokens) == 1
    assert f.net.places["dest_b"].tokens[0].id == composite.id


def test_guard_is_serialized_in_output_arc_to_dict() -> None:
    arc = OutputArc(place="p", expr=Ref("x"), guard="CNC_A")
    d = arc.to_dict()
    assert d["guard"] == "CNC_A"


def test_guard_is_optional_defaults_to_none() -> None:
    arc = OutputArc(place="p", expr=Ref("x"))
    assert arc.guard is None
    d = arc.to_dict()
    assert "guard" not in d


# --------------------------------------------------------------------------- #
# Engine: token aging + per-arc min_age guard                                 #
# --------------------------------------------------------------------------- #

def test_step_increments_age_of_tokens_in_places() -> None:
    f = Flow()
    f.place("p")
    f.place("q")
    f.transition(
        "t",
        consume=[consume("p", "x")],
        produce=[emit("q", "x")],
        phases=[Phase("run", 1)],
    )
    eng = PetriEngine(f.build())
    seed = Token(kind="part")
    eng.net.places["p"].add(seed)

    assert eng.net.places["p"].tokens[0].age == 0
    eng.tick()
    assert eng.net.places["p"].tokens[0].age == 1
    eng.tick()
    eng.tick()
    assert eng.net.places["p"].tokens[0].age == 3
    # Identity preserved through aging.
    assert eng.net.places["p"].tokens[0].id == seed.id


def test_min_age_arc_blocks_until_dwell_time_satisfied() -> None:
    from petri import InputArc

    f = Flow()
    f.place("p")
    f.place("q")
    f.transition(
        "t",
        consume=[InputArc(place="p", bind="x", min_age=3)],
        produce=[emit("q", "x")],
        phases=[Phase("run", 1)],
    )
    eng = PetriEngine(f.build())
    eng.net.places["p"].add(Token(kind="part"))

    # Not enabled yet — token age is 0, needs 3.
    assert eng.enabled_transitions() == []
    eng.tick(); assert eng.enabled_transitions() == []
    eng.tick(); assert eng.enabled_transitions() == []
    eng.tick(); assert eng.enabled_transitions() != []   # age now 3


def test_produced_token_starts_at_age_zero() -> None:
    f = Flow()
    f.place("p")
    f.place("q")
    f.transition(
        "t",
        consume=[consume("p", "x")],
        produce=[emit("q", "x")],
        phases=[Phase("run", 1)],
    )
    eng = PetriEngine(f.build())
    aged_seed = Token(kind="part").aged_by(99)
    eng.net.places["p"].add(aged_seed)

    inst = eng.fire("t")
    eng.tick()  # completes and also ages all in-place tokens
    # Token now in q; should be age 0 (just produced this same step).
    assert len(eng.net.places["q"].tokens) == 1
    assert eng.net.places["q"].tokens[0].age == 0
