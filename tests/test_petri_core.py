"""Tests for the petri-net core (declarative arcs, composite tokens, engine)."""
from __future__ import annotations

import pytest

from petri import (
    DeviceCommand, Flow, GoalRule, Group, InputArc, MacroTransition, MergeNode, NodeLayout,
    OutputArc, Pack, PetriNet, PetriEngine, Phase, Place, Ref, ResourcePool, ResourceToken,
    StateTransition, Token, Transition, FirstAvailable, RandomChoice, RoundRobin,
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
# Renamed unpack/pack                                                         #
# --------------------------------------------------------------------------- #

def test_unpack_with_rename_dict_syntax() -> None:
    """unpack: {role: var} binds sub-tokens under custom variable names."""
    f = Flow()
    f.place("p"); f.place("q")
    composite = pack({"part": Token(kind="part", data={"label": "P1"})}, kind="comp")
    f.net.places["p"].add(composite)
    # Dict-style unpack: role "part" → var "myPart"
    arc = InputArc(place="p", bind="x", unpack={"part": "myPart"})
    f.transition("t", consume=[arc], produce=[emit("q", "myPart")])
    eng = PetriEngine(f.build())
    assert [t.id for t, _ in eng.enabled_transitions()] == ["t"]
    eng.fire("t"); eng.tick()
    assert f.net.places["q"].tokens[0].data["label"] == "P1"


def test_pack_with_rename_dict_syntax() -> None:
    """pack: {role: var} uses custom role names in the output composite."""
    f = Flow()
    f.place("p"); f.place("q"); f.place("free")
    f.net.places["p"].add(Token(kind="part"))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    f.transition(
        "t",
        consume=[consume("p", "part"), consume("free", "robot")],
        produce=[OutputArc(place="q", expr=Pack(roles={"payload": "part", "holder": "robot"}))],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    tok = f.net.places["q"].tokens[0]
    assert tok.is_composite
    assert "payload" in tok.parts
    assert "holder" in tok.parts
    assert tok.parts["payload"].kind == "part"
    assert tok.parts["holder"].resource_id == "R1"


def test_renamed_unpack_then_renamed_pack_cycle() -> None:
    """Full cycle: unpack with rename, repack with different role names."""
    f = Flow()
    f.place("in"); f.place("out"); f.place("free")
    comp = pack({"part": Token(kind="part"), "tool": Token(kind="tool")}, kind="assembly")
    f.net.places["in"].add(comp)
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    # Unpack with rename, repack with different role names
    f.transition(
        "process",
        consume=[
            InputArc(place="in", bind="x", unpack={"part": "myPart", "tool": "myTool"}),
            consume("free", "robot"),
        ],
        produce=[
            OutputArc(place="out", expr=Pack(roles={"finished": "myPart", "used": "myTool"})),
            emit("free", "robot", is_return=True),
        ],
    )
    eng = PetriEngine(f.build())
    eng.fire("process"); eng.tick()
    tok = f.net.places["out"].tokens[0]
    assert tok.is_composite
    assert set(tok.parts) == {"finished", "used"}


def test_unpack_rename_avoids_conflict() -> None:
    """Two arcs with same role name can use rename to avoid a variable clash."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("out"); f.place("free")
    f.net.places["a"].add(pack({"part": Token(kind="part", data={"label": "A"})}))
    f.net.places["b"].add(pack({"part": Token(kind="part", data={"label": "B"})}))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    f.transition(
        "merge",
        consume=[
            InputArc(place="a", bind="x", unpack={"part": "partA"}),
            InputArc(place="b", bind="y", unpack={"part": "partB"}),
            consume("free", "robot"),
        ],
        produce=[
            OutputArc(place="out", expr=Pack(roles={"first": "partA", "second": "partB"})),
            emit("free", "robot", is_return=True),
        ],
    )
    eng = PetriEngine(f.build())
    eng.fire("merge"); eng.tick()
    tok = f.net.places["out"].tokens[0]
    assert tok.parts["first"].data["label"] == "A"
    assert tok.parts["second"].data["label"] == "B"


def test_unpack_list_syntax_still_works() -> None:
    """List-style unpack [a, b] is still accepted (identity mapping)."""
    f = Flow()
    f.place("p"); f.place("q"); f.place("free")
    composite = pack({"part": Token(kind="part"), "tool": Token(kind="tool")})
    f.net.places["p"].add(composite)
    f.transition(
        "t",
        consume=[consume("p", "x", unpack=("part", "tool"))],
        produce=[emit("q", "part"), emit("free", "tool")],
    )
    eng = PetriEngine(f.build())
    assert [t.id for t, _ in eng.enabled_transitions()] == ["t"]


def test_pack_list_syntax_still_works() -> None:
    """List-style pack [a, b] is still accepted (identity mapping)."""
    f = Flow()
    f.place("p"); f.place("q"); f.place("free")
    f.net.places["p"].add(Token(kind="part"))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    f.transition(
        "t",
        consume=[consume("p", "part"), consume("free", "robot")],
        produce=[emit_pack("q", ["part", "robot"])],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    tok = f.net.places["q"].tokens[0]
    assert set(tok.parts) == {"part", "robot"}


def test_validation_rejects_unbound_variable_in_renamed_pack() -> None:
    """A Pack referencing an unbound variable (even with renamed roles) fails."""
    f = Flow()
    f.place("p"); f.place("q")
    with pytest.raises(ValueError, match="unbound"):
        f.transition(
            "t",
            consume=[consume("p", "x")],
            produce=[OutputArc(place="q", expr=Pack(roles={"out": "nonexistent"}))],
        )


# --------------------------------------------------------------------------- #
# Optional unpack / pack                                                      #
# --------------------------------------------------------------------------- #

def test_optional_unpack_skips_missing_role() -> None:
    """unpack: [?part] binds part when present, silently skips when absent."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("free")
    # Composite WITHOUT the optional role.
    f.net.places["a"].add(pack({"tool": Token(kind="tool")}))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    f.transition(
        "t",
        consume=[
            InputArc(place="a", bind="x", unpack={"tool": "tool", "part": "part"},
                     optional_roles={"part"}),
            consume("free", "robot"),
        ],
        produce=[
            OutputArc(place="b", expr=Pack(roles={"tool": "tool", "part": "part"})),
            emit("free", "robot", is_return=True),
        ],
    )
    eng = PetriEngine(f.build())
    assert eng.enabled_transitions()
    eng.fire("t"); eng.tick()
    tok = f.net.places["b"].tokens[0]
    assert tok.is_composite
    assert "tool" in tok.parts
    assert "part" not in tok.parts  # omitted because part was absent


def test_optional_unpack_binds_when_role_present() -> None:
    """Same optional unpack binds the variable when the role exists."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("free")
    # Composite WITH the optional role.
    f.net.places["a"].add(pack({"tool": Token(kind="tool"),
                                "part": Token(kind="part")}))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    f.transition(
        "t",
        consume=[
            InputArc(place="a", bind="x", unpack={"tool": "tool", "part": "part"},
                     optional_roles={"part"}),
            consume("free", "robot"),
        ],
        produce=[
            OutputArc(place="b", expr=Pack(roles={"tool": "tool", "part": "part"})),
            emit("free", "robot", is_return=True),
        ],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    tok = f.net.places["b"].tokens[0]
    assert "part" in tok.parts


def test_optional_unpack_does_not_block_enabled() -> None:
    """A token missing an optional role is still a valid binding."""
    f = Flow()
    f.place("p"); f.place("q")
    f.net.places["p"].add(pack({"a": Token(kind="a")}))
    arc = InputArc(place="p", bind="x",
                   unpack={"a": "a", "b": "b"},
                   optional_roles={"b"})
    f.transition("t", consume=[arc], produce=[emit("q", "a")])
    eng = PetriEngine(f.build())
    assert [t.id for t, _ in eng.enabled_transitions()] == ["t"]


def test_optional_unpack_only_skips_declared_optional() -> None:
    """A non-optional missing role still blocks the binding."""
    f = Flow()
    f.place("p"); f.place("q")
    f.net.places["p"].add(pack({"a": Token(kind="a")}))
    arc = InputArc(place="p", bind="x",
                   unpack={"a": "a", "b": "b"},
                   optional_roles=set())  # b is NOT optional
    f.transition("t", consume=[arc], produce=[emit("q", "a")])
    eng = PetriEngine(f.build())
    assert eng.enabled_transitions() == []


def test_yael_optional_parsing_from_yaml_list() -> None:
    """YAML `unpack: [a, ?b]` creates the right InputArc."""
    from petri.scenarios import _build_input_arc
    arc = _build_input_arc({"place": "p", "bind": "x", "unpack": ["a", "?b"]})
    assert arc.unpack == {"a": "a", "b": "b"}
    assert arc.optional_roles == {"b"}


def test_yael_optional_parsing_from_yaml_dict() -> None:
    """YAML `unpack: {a: x, ?b: y}` creates the right InputArc."""
    from petri.scenarios import _build_input_arc
    arc = _build_input_arc({"place": "p", "bind": "x", "unpack": {"a": "x", "?b": "y"}})
    assert arc.unpack == {"a": "x", "b": "y"}
    assert arc.optional_roles == {"b"}


def test_yael_optional_inline_flow_sequence() -> None:
    """YAML `unpack: [vise, ?part, ts]` — ?part becomes {part: None} dict."""
    from petri.scenarios import _build_input_arc
    import yaml
    raw = yaml.safe_load("unpack: [vise, ?part, ts]")
    arc = _build_input_arc({"place": "p", "bind": "x", "unpack": raw["unpack"]})
    assert arc.unpack == {"vise": "vise", "part": "part", "ts": "ts"}
    assert arc.optional_roles == {"part"}


# --------------------------------------------------------------------------- #
# Pack fallback (first bound wins) — pass-through for machining                #
# --------------------------------------------------------------------------- #

def _machine_process_net() -> PetriNet:
    """A transition that advances part→semi and semi→done, keeping an existing
    done part via the fallback pack."""
    f = Flow()
    f.place("machine", capacity=1)
    f.transition(
        "process",
        consume=[InputArc(
            "machine", "v",
            unpack={"vise": "vise", "part": "part", "semipart": "semipart",
                    "donepart": "donepart"},
            optional_roles={"part", "semipart", "donepart"},
        )],
        produce=[OutputArc(
            "machine",
            Pack(roles={"vise": "vise", "semipart": "part",
                        "donepart": ("semipart", "donepart")}),
        )],
    )
    return f.build()


def test_pack_fallback_advances_semi_to_done() -> None:
    net = _machine_process_net()
    semi = Token(kind="part", data={"label": "S"})
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1"),
                                    "semipart": semi}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    tok = net.places["machine"].tokens[0]
    assert "semipart" not in tok.parts
    assert tok.parts["donepart"] is semi


def test_pack_fallback_keeps_donepart_when_nothing_advanced() -> None:
    net = _machine_process_net()
    done = Token(kind="part", data={"label": "D"})
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1"),
                                    "donepart": done}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    assert net.places["machine"].tokens[0].parts["donepart"] is done


def test_pack_fallback_advances_raw_and_keeps_donepart() -> None:
    net = _machine_process_net()
    raw = Token(kind="part", data={"label": "R"})
    done = Token(kind="part", data={"label": "D"})
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1"),
                                    "part": raw, "donepart": done}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    tok = net.places["machine"].tokens[0]
    assert tok.parts["semipart"] is raw
    assert tok.parts["donepart"] is done


def test_pack_fallback_omits_role_when_none_bound() -> None:
    net = _machine_process_net()
    net.places["machine"].add(pack({"vise": ResourceToken(resource_type="vise", resource_id="V1")}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    tok = net.places["machine"].tokens[0]
    assert set(tok.parts) == {"vise"}


def test_pack_fallback_serialises_as_list() -> None:
    net = _machine_process_net()
    d = net.transitions["process"].produce[0].to_dict()
    assert d["expr"]["pack"]["donepart"] == ["semipart", "donepart"]


# --------------------------------------------------------------------------- #
# State transition — attribute transition table on a pack role                #
# --------------------------------------------------------------------------- #

def _machine_state_net() -> PetriNet:
    """process re-packs {vise, part} advancing part's state raw→semi→done."""
    f = Flow()
    f.place("machine", capacity=1)
    f.transition(
        "process",
        consume=[InputArc(
            "machine", "v",
            unpack={"vise": "vise", "part": "part"},
            optional_roles={"part"},
        )],
        produce=[OutputArc(
            "machine",
            Pack(roles={
                "vise": "vise",
                "part": StateTransition(
                    "part", table={"raw": "semi", "semi": "done", "done": "done"}),
            }),
        )],
    )
    return f.build()


def test_state_transition_advances_raw_to_semi() -> None:
    net = _machine_state_net()
    raw = Token(kind="part", data={"label": "R", "state": "raw"})
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1"), "part": raw}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    tok = net.places["machine"].tokens[0]
    assert tok.parts["part"].data["state"] == "semi"
    assert tok.parts["part"].id == raw.id  # same part, advanced in place


def test_state_transition_advances_semi_to_done() -> None:
    net = _machine_state_net()
    semi = Token(kind="part", data={"label": "S", "state": "semi"})
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1"), "part": semi}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    assert net.places["machine"].tokens[0].parts["part"].data["state"] == "done"


def test_state_transition_keeps_done_done() -> None:
    net = _machine_state_net()
    done = Token(kind="part", data={"label": "D", "state": "done"})
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1"), "part": done}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    assert net.places["machine"].tokens[0].parts["part"].data["state"] == "done"


def test_state_transition_leaves_unknown_state_as_is() -> None:
    net = _machine_state_net()
    odd = Token(kind="part", data={"label": "O", "state": "polished"})
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1"), "part": odd}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    assert net.places["machine"].tokens[0].parts["part"].data["state"] == "polished"


def test_state_transition_omits_role_when_part_absent() -> None:
    net = _machine_state_net()
    net.places["machine"].add(pack({"vise": ResourceToken("vise", "V1")}))
    eng = PetriEngine(net)
    eng.fire("process"); eng.tick()
    tok = net.places["machine"].tokens[0]
    assert set(tok.parts) == {"vise"}


def test_state_transition_serialises_nested_in_pack() -> None:
    net = _machine_state_net()
    d = net.transitions["process"].produce[0].to_dict()
    assert d["expr"]["pack"]["part"] == {
        "ref": "part", "state": {"raw": "semi", "semi": "done", "done": "done"}}


def test_state_transition_validate_unbound_ref() -> None:
    f = Flow()
    f.place("machine")
    with pytest.raises(ValueError):
        f.transition(
            "process",
            consume=[InputArc("machine", "v", unpack={"vise": "vise"})],
            produce=[OutputArc(
                "machine", Pack(roles={"part": StateTransition("ghost", table={"a": "b"})}))],
        )


def test_state_transition_custom_attr() -> None:
    f = Flow()
    f.place("machine", capacity=1)
    f.transition(
        "process",
        consume=[InputArc("machine", "v", unpack={"part": "part"},
                          optional_roles={"part"})],
        produce=[OutputArc(
            "machine",
            Pack(roles={"part": StateTransition("part", attr="tolerance",
                                                table={"0.5": "0.1"})}),
        )],
    )
    f.net.places["machine"].add(
        pack({"part": Token(kind="part", data={"tolerance": "0.5"})}))
    eng = PetriEngine(f.build())
    eng.fire("process"); eng.tick()
    assert f.net.places["machine"].tokens[0].parts["part"].data["tolerance"] == "0.1"


# --------------------------------------------------------------------------- #
# Dot notation — access sub-token parts without explicit unpack               #
# --------------------------------------------------------------------------- #

def test_dot_notation_ref_sub_token() -> None:
    """ref: held.part resolves through the composite's parts."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("free")
    f.net.places["a"].add(pack({"tool": Token(kind="tool"), "part": Token(kind="part", data={"label": "P1"})}))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    f.transition(
        "t",
        consume=[consume("a", "held"), consume("free", "robot")],
        produce=[emit("b", "held.part"), emit("free", "robot", is_return=True)],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    assert f.net.places["b"].tokens[0].data["label"] == "P1"
    assert not f.net.places["b"].tokens[0].is_composite


def test_dot_notation_pack_role() -> None:
    """pack: {result: held.part} uses dotted access for the source variable."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("free")
    f.net.places["a"].add(pack({"tool": Token(kind="tool"), "part": Token(kind="part")}))
    ResourcePool(f.net.places["free"], "robot").create(["R1"])
    f.transition(
        "t",
        consume=[consume("a", "held"), consume("free", "robot")],
        produce=[
            OutputArc(place="b", expr=Pack(roles={"result": "held.part"})),
            emit("free", "robot", is_return=True),
        ],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    assert f.net.places["b"].tokens[0].parts["result"].kind == "part"


def test_dot_notation_chained_parts() -> None:
    """ref: outer.inner.val traverses nested composites."""
    f = Flow()
    f.place("a"); f.place("b")
    inner = pack({"val": Token(kind="leaf")})
    outer = pack({"inner": inner})
    f.net.places["a"].add(outer)
    f.transition("t", consume=[consume("a", "x")], produce=[emit("b", "x.inner.val")])
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    assert f.net.places["b"].tokens[0].kind == "leaf"


def test_validation_passes_dot_notation_ref() -> None:
    """ref: held.part passes validation when held is bound."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition("t", consume=[consume("a", "held")], produce=[emit("b", "held.part")])
    eng = PetriEngine(f.build())
    # Validation passed at construction — no ValueError raised.


def test_validation_rejects_dot_notation_with_unbound_base() -> None:
    """ref: missing.part fails validation when missing is not bound."""
    f = Flow()
    f.place("a"); f.place("b")
    with pytest.raises(ValueError, match="not bound"):
        f.transition("t", consume=[consume("a", "x")], produce=[emit("b", "missing.part")])# --------------------------------------------------------------------------- #
# Resource semantics                                                          #
    """Two parts; one robot. After pick, the robot is INSIDE the held composite,
    so it's not in the free pool — second pick can't fire."""
    f = Flow()
    f.place("raw"); f.place("free"); f.place("held")
    f.transition(
        "pick",
        consume=[consume("raw", "p"), consume("free", "r")],
        produce=[emit_pack("held", ["p", "r"])],
        static_phases=[Phase("grasp", duration=2)],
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
        static_phases=[Phase("approach", 2), Phase("contact", 1), Phase("retreat", 2)],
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
        static_phases=[Phase("soak", 3), Phase("rinse", 3)],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())

    inst = eng.fire("wash")
    eng.tick(); eng.tick(); eng.tick()

    snap = inst.to_dict()
    assert snap["phase_index"] == 1
    assert snap["phase_elapsed"] == 0
    assert snap["phase_duration"] == 3
    assert snap["total_elapsed"] == 3
    assert snap["total_duration"] == 6


def test_fire_phases_live_on_instance_not_transition() -> None:
    """The instance carries its own bound phases; the transition's declared
    phases are never mutated by firing."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("gripper_free")
    t = f.transition(
        "grab",
        consume=[consume("a", "x"), consume("gripper_free", "gripper")],
        produce=[emit("b", "x")],
        static_phases=[Phase("$gripper.grasp",
                             command=DeviceCommand("$gripper", "grasp"))],
    )
    f.net.places["a"].add(Token())
    f.net.places["gripper_free"].add(
        ResourceToken(resource_type="gripper", resource_id="G1",
                      data={"device": "gripper1"}))
    eng = PetriEngine(f.build())

    inst = eng.fire("grab")

    assert inst.phases[0].command.device_id == "gripper1"
    assert t.static_phases[0].command.device_id == "$gripper"
    assert inst.to_dict()["phase_name"] == "gripper1.grasp"


def test_transition_static_phases_are_immutable() -> None:
    """The declared phases tuple cannot be reassigned — resolved phases have
    nowhere to leak back onto the transition."""
    f = Flow()
    f.place("a"); f.place("b")
    t = f.transition(
        "wash",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("soak", 3)],
    )
    assert isinstance(t.static_phases, tuple)
    with pytest.raises(TypeError):
        t.static_phases = [Phase("hijacked", 1)]


def test_overlapping_instances_complete_independently() -> None:
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "wash",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("soak", 3), Phase("rinse", 3)],
    )
    for label in ("P1", "P2", "P3"):
        f.net.places["a"].add(Token(kind="part").with_data(label=label))
    eng = PetriEngine(f.build())

    for _ in range(3):
        eng.fire("wash")
        eng.tick()
    for _ in range(3):
        eng.tick()
    assert [(t.data["label"], eng.clock - t.birthday) for t in f.net.places["b"].tokens] == [("P1", 0)]

    eng.tick()
    assert [(t.data["label"], eng.clock - t.birthday) for t in f.net.places["b"].tokens] == [("P1", 1), ("P2", 0)]

    eng.tick()
    assert [(t.data["label"], eng.clock - t.birthday) for t in f.net.places["b"].tokens] == [
        ("P1", 2), ("P2", 1), ("P3", 0),
    ]


def test_manual_phase_blocks_until_complete_phase_call() -> None:
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("rough", 1), Phase("confirm", manual=True), Phase("done", 1)],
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


def test_command_phase_stalls_on_tick_and_completes_via_command_completion() -> None:
    """A device-command phase stalls on tick (like manual) and advances
    only via complete_command_phase (the DeviceMonitor's job)."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("cut", 2, command=DeviceCommand("machine", "run"))],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("machine")
    assert inst.state.value == "running"
    for _ in range(20):
        eng.tick()                      # ticks do nothing — device gate
    assert inst.state.value == "running"
    assert inst.phase_remaining == -1
    eng.complete_command_phase(inst.id)  # device finished
    assert inst.state.value == "done"
    assert len(f.net.places["b"].tokens) == 1


def test_operator_cannot_complete_a_command_phase() -> None:
    """The device owns a command phase's completion — complete_phase (the
    operator's verb) must refuse it, or a click advances the net past
    hardware that is still moving."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("cut", 2, command=DeviceCommand("machine", "run"))],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("machine")
    with pytest.raises(RuntimeError, match="device-owned"):
        eng.complete_phase(inst.id)
    assert inst.phase_index == 0
    assert inst.state.value == "running"


def test_command_completion_refuses_a_non_command_phase() -> None:
    """A device completion answers the command phase it was issued for; on
    any other phase it would advance work the device never did."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("confirm", manual=True)],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("machine")
    with pytest.raises(RuntimeError, match="not on a command phase"):
        eng.complete_command_phase(inst.id)
    assert inst.state.value == "running"


def test_command_phase_is_not_instant_completed() -> None:
    """A command phase must never auto-complete at fire time, even at
    duration 0 — the device decides when it is done."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("cut", 0, command=DeviceCommand("machine", "run"))],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("machine")
    assert inst.state.value == "running"
    assert len(f.net.places["b"].tokens) == 0
    eng.complete_command_phase(inst.id)
    assert inst.state.value == "done"


def test_later_manual_phase_blocks_instant_completion() -> None:
    """A zero-duration first phase must not let fire() skip a manual phase
    further down the list — the operator confirmation is the point."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("prep", 0), Phase("confirm", manual=True)],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("machine")
    assert inst.state.value == "running"
    assert len(f.net.places["b"].tokens) == 0
    eng.tick()                          # prep (0) done → enter manual
    for _ in range(20):
        eng.tick()
    assert inst.state.value == "running"
    eng.complete_phase(inst.id)
    assert inst.state.value == "done"
    assert len(f.net.places["b"].tokens) == 1


def test_later_command_phase_blocks_instant_completion() -> None:
    """Same for a zero-duration command phase after a zero prep phase:
    the device decides when it is done, never fire()."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[
            Phase("prep", 0),
            Phase("cut", 0, command=DeviceCommand("machine", "run")),
        ],
    )
    f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("machine")
    assert inst.state.value == "running"
    eng.tick()                          # prep (0) done → enter command
    assert inst.phase_index == 1
    for _ in range(20):
        eng.tick()
    assert inst.state.value == "running"
    eng.complete_command_phase(inst.id)
    assert inst.state.value == "done"


def test_gated_resource_blocks_instant_completion() -> None:
    """An operator-gated resource stalls ticks; fire()'s instant path must
    respect the same gate."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("free")
    f.transition(
        "use",
        consume=[consume("a", "x"), consume("free", "r")],
        produce=[emit("b", "x"), emit("free", "r", is_return=True)],
        static_phases=[Phase("run", 0)],
    )
    f.net.places["a"].add(Token())
    ResourcePool(f.net.places["free"], "cnc").create(["CNC_A"])
    eng = PetriEngine(f.build())
    eng.set_manual_resource("CNC_A", True)
    inst = eng.fire("use")
    assert inst.state.value == "running"
    eng.set_manual_resource("CNC_A", False)
    eng.tick()
    assert inst.state.value == "done"


def test_phase_serializes_command_in_to_dict() -> None:
    f = Flow()
    f.place("a"); f.place("b")
    t = f.transition(
        "machine",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("cut", 2, command=DeviceCommand("machine", "run", {"speed": 1}))],
    )
    assert t.to_dict()["phases"][0]["command"] == {
        "device": "machine", "name": "run", "args": {"speed": 1},
    }
    plain_t = f.transition(
        "plain", consume=[consume("a", "x")], produce=[emit("b", "x")],
    )
    assert "command" not in plain_t.to_dict()["phases"][0]


def test_return_tokens_puts_a_merge_consumed_token_in_its_input_place() -> None:
    """Returning a failed instance's tokens must put a token consumed through
    a merge back in the concrete input place it came from — the merge is
    only a view."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("dst")
    f.net.add_merge(MergeNode("m", inputs=("a", "b")))
    f.transition(
        "work",
        consume=[consume("m", "x")],
        produce=[emit("dst", "x")],
        static_phases=[Phase("run", 2)],
    )
    tok = Token()
    f.net.places["b"].add(tok)
    eng = PetriEngine(f.build())
    inst = eng.fire("work")
    assert len(f.net.places["b"].tokens) == 0
    eng.fail(inst.id, "device refused")
    assert inst.state.value == "failed"
    eng.return_tokens(inst.id)
    assert [t.id for t in f.net.places["b"].tokens] == [tok.id]
    assert len(f.net.places["a"].tokens) == 0
    assert [t.id for t in f.net.merges["m"].tokens] == [tok.id]


def test_done_instances_leave_the_live_set_but_failed_stay() -> None:
    """The marking is the state: a done instance's outputs are in the
    marking and its record is the transition_completed event — carrying it
    further would grow every tick scan, history frame and snapshot for the
    life of the run. A failed instance is an unresolved condition the
    operator must still see, so it stays."""
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition(
        "work",
        consume=[consume("src", "x")],
        produce=[emit("dst", "x")],
        static_phases=[Phase("run", 1)],
    )
    f.net.places["src"].add(Token())
    f.net.places["src"].add(Token())
    eng = PetriEngine(f.build())

    done = eng.fire("work")
    eng.tick()
    assert done.state.value == "done"
    assert done.id not in eng.instances

    failed = eng.fire("work")
    eng.fail(failed.id, "device refused")
    assert failed.id in eng.instances

    # Frames and snapshots follow the same rule.
    frame = eng.history_frame(len(eng.events) - 1)
    assert [i["state"] for i in frame["instances"]] == ["failed"]
    assert [i["state"] for i in eng.snapshot()["instances"]] == ["failed"]


def test_fail_cannot_touch_a_finished_instance() -> None:
    """A DONE instance already produced its outputs and left the live set —
    failing it must not duplicate its consumed tokens back into the
    marking."""
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition(
        "work",
        consume=[consume("src", "x")],
        produce=[emit("dst", "x")],
        static_phases=[Phase("run", 1)],
    )
    f.net.places["src"].add(Token())
    eng = PetriEngine(f.build())
    inst = eng.fire("work")
    eng.tick()
    assert inst.state.value == "done"
    with pytest.raises(KeyError):
        eng.fail(inst.id, "too late")
    assert len(f.net.places["src"].tokens) == 0
    assert len(f.net.places["dst"].tokens) == 1


def test_merge_consumption_appears_in_snapshot_immediately() -> None:
    """When an async transition fires from a merge, the snapshot taken
    immediately after fire shows: the instance present, the consumed
    token removed from the input place, and no output token yet.
    The incoming-arc pulse (place->merge->transition) relies on this
    ordering -- the instance appearing in the snapshot is the signal to
    animate, and by that point the input has already been consumed."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("dst")
    f.net.add_merge(MergeNode("merged", inputs=("a", "b")))
    f.transition(
        "t",
        consume=[consume("merged", "x")],
        produce=[emit("dst", "x")],
        static_phases=[Phase("work", 5)],
    )
    f.net.places["a"].add(Token("part", data={"label": "A"}))
    f.net.places["b"].add(Token("part", data={"label": "B"}))
    eng = PetriEngine(f.build())

    inst = eng.fire("t")
    snap = eng.snapshot()

    # Instance appears immediately (still running).
    assert len(snap["instances"]) == 1
    assert snap["instances"][0]["state"] == "running"

    # Consumed token removed from its input place.
    assert len(f.net.places["a"].tokens) == 0

    # Other input place unaffected.
    assert len(f.net.places["b"].tokens) == 1

    # No output token yet.
    assert len(f.net.places["dst"].tokens) == 0

    for _ in range(5):
        eng.tick()

    # After completion: output token arrives; the done instance has left
    # the live set (its record is the transition_completed event).
    snap = eng.snapshot()
    assert len(f.net.places["dst"].tokens) == 1
    assert snap["instances"] == []


def test_async_transition_does_not_drop_output_tokens_before_completion() -> None:
    """Output tokens must not appear before the transition fully completes.
    The arc-pulse animation depends on this ordering: it fires when the
    token count of a place increases, so for async transitions the pulse
    must wait until completion, not fire on instance creation."""
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition(
        "work",
        consume=[consume("src", "x")],
        produce=[emit("dst", "x")],
        static_phases=[Phase("work", 5)],
    )
    f.net.places["src"].add(Token())
    eng = PetriEngine(f.build())

    assert len(f.net.places["dst"].tokens) == 0   # no tokens yet

    inst = eng.fire("work")
    assert len(f.net.places["src"].tokens) == 0   # input consumed
    assert len(f.net.places["dst"].tokens) == 0   # output NOT yet placed

    for _ in range(5):
        eng.tick()

    assert len(f.net.places["dst"].tokens) == 1   # now arrived


def test_resource_gating_pauses_running_instance() -> None:
    f = Flow()
    f.place("a"); f.place("b"); f.place("free")
    f.transition(
        "use",
        consume=[consume("a", "x"), consume("free", "r")],
        produce=[emit("b", "x"), emit("free", "r", is_return=True)],
        static_phases=[Phase("run", duration=2)],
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
        static_phases=[Phase("run", duration=10)],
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

def test_token_birthday_defaults_to_zero() -> None:
    t = Token(kind="part")
    assert t.birthday == 0


def test_age_is_clock_minus_birthday() -> None:
    t = Token(kind="part")
    assert t.age(0) == 0
    assert t.age(5) == 5
    assert t.age(10) == 10


def test_at_age_zero_sets_birthday_to_clock() -> None:
    tok = Token(kind="part")
    fresh = tok.at_age_zero(clock=7)
    assert fresh.birthday == 7
    assert fresh.id == tok.id
    # Returns same instance when birthday already matches.
    assert fresh.at_age_zero(clock=7) is fresh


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
        static_phases=[Phase("run", 1)],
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
        static_phases=[Phase("run", 1)],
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
        static_phases=[Phase("run", 1)],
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
# MergeNode dataclass (mutable, with token list)                               #
# --------------------------------------------------------------------------- #

def test_merge_node_can_set_label_after_init() -> None:
    """MergeNode is no longer frozen — mutable fields work."""
    m = MergeNode("m")
    m.label = "my merge"
    assert m.label == "my merge"


def test_merge_tokens_list_is_empty_by_default() -> None:
    m = MergeNode("m")
    assert m.tokens == []


def test_merge_to_dict_does_not_include_tokens() -> None:
    """Runtime token state stays out of serialization."""
    tok = Token()
    m = MergeNode("m")
    m.tokens.append(tok)
    d = m.to_dict()
    assert "tokens" not in d


# --------------------------------------------------------------------------- #
# Place ↔ MergeNode wiring (merge_views + token propagation)                  #
# --------------------------------------------------------------------------- #

def test_merge_receives_tokens_from_input_place() -> None:
    """Adding a token to an input place also adds it to the merge's list."""
    f = Flow()
    f.place("p")
    f.net.add_merge(MergeNode("m", inputs=("p",)))
    tok = Token()
    f.net.places["p"].add(tok)
    assert tok in f.net.merges["m"].tokens


def test_merge_loses_tokens_on_input_place_remove() -> None:
    """Removing from an input place also removes from the merge's list."""
    f = Flow()
    f.place("p")
    f.net.add_merge(MergeNode("m", inputs=("p",)))
    tok = Token()
    f.net.places["p"].add(tok)
    f.net.places["p"].remove(tok)
    assert tok not in f.net.merges["m"].tokens


def test_merge_unites_multiple_input_places() -> None:
    """Two input places both feed the same merge."""
    f = Flow()
    f.place("a")
    f.place("b")
    f.net.add_merge(MergeNode("m", inputs=("a", "b")))
    ta = Token()
    tb = Token()
    f.net.places["a"].add(ta)
    f.net.places["b"].add(tb)
    assert list(f.net.merges["m"].tokens) == [ta, tb]


def test_merge_tokens_are_aged_on_tick() -> None:
    """After tick(), merge tokens reference the aged copy (same id)."""
    f = Flow()
    f.place("p")
    f.net.add_merge(MergeNode("m", inputs=("p",)))
    tok = Token()
    f.net.places["p"].add(tok)
    eng = PetriEngine(f.build())
    eng.tick()
    assert len(f.net.merges["m"].tokens) == 1
    assert f.net.merges["m"].tokens[0].age(eng.clock) == 1


def test_place_merge_views_wired_by_add_merge() -> None:
    f = Flow()
    f.place("p")
    m = MergeNode("m", inputs=("p",))
    f.net.add_merge(m)
    assert f.net.places["p"].merge_views == [m]


def test_two_merges_on_one_place_both_receive_tokens() -> None:
    f = Flow()
    f.place("p")
    m1 = MergeNode("m1", inputs=("p",))
    m2 = MergeNode("m2", inputs=("p",))
    f.net.add_merge(m1)
    f.net.add_merge(m2)
    tok = Token()
    f.net.places["p"].add(tok)
    assert tok in m1.tokens
    assert tok in m2.tokens


# --------------------------------------------------------------------------- #
# Merge nodes (virtual OR-join place)                                         #
# --------------------------------------------------------------------------- #

def test_basic_transition_from_merge_resolves_input() -> None:
    """A transition that consumes from a merge node sees the union of its
    inputs' tokens and can fire."""
    f = Flow()
    f.place("src_a")
    f.place("src_b")
    f.place("dst")
    f.net.add_merge(MergeNode("merged", inputs=("src_a", "src_b")))
    f.transition(
        "t",
        consume=[consume("merged", "x")],
        produce=[emit("dst", "x")],
    )
    tok_a = Token(kind="part", data={"label": "A"})
    tok_b = Token(kind="part", data={"label": "B"})
    f.net.places["src_a"].add(tok_a)
    f.net.places["src_b"].add(tok_b)

    eng = PetriEngine(f.build())
    # Should be enabled — merge exposes both tokens
    enabled = eng.enabled_transitions()
    assert len(enabled) == 1
    assert len(enabled[0][1]) == 2  # two bindings (one per token)

    # Fire with the token from src_a
    eng.fire("t", [tok_a.id])
    eng.tick()
    assert len(f.net.places["dst"].tokens) == 1
    assert f.net.places["dst"].tokens[0].data["label"] == "A"
    # Token removed from src_a, but src_b still has its token
    assert len(f.net.places["src_a"].tokens) == 0
    assert len(f.net.places["src_b"].tokens) == 1


def test_merge_marking_shows_in_snapshot() -> None:
    """The engine snapshot includes computed merge-node markings."""
    f = Flow()
    f.place("p")
    f.place("q")
    f.net.add_merge(MergeNode("merged", inputs=("p", "q")))
    f.net.places["p"].add(Token(kind="a"))
    f.net.places["q"].add(Token(kind="b"))

    eng = PetriEngine(f.build())
    snap = eng.snapshot()
    merge_tokens = snap["merge_marking"].get("merged", [])
    kinds = {t["kind"] for t in merge_tokens}
    assert kinds == {"a", "b"}


def test_drain_events_hands_over_each_delta_once() -> None:
    """The publisher drains deltas; a snapshot is a pure read that must not
    steal them (a GET or a new subscriber would rob the SSE stream)."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition("t", consume=[consume("a", "x")], produce=[emit("b", "x")])
    f.net.places["a"].add(Token("part"))
    eng = PetriEngine(f.build())

    assert eng.drain_events() == []

    eng.fire("t")
    snap = eng.snapshot()
    assert snap["events"] == []          # reading is not consuming
    pending = eng.drain_events()
    assert [e["type"] for e in pending] == ["transition_fired"]
    assert pending[0]["payload"]["transition_id"] == "t"
    assert eng.drain_events() == []      # handed over exactly once

    eng.tick()
    pending = eng.drain_events()
    assert [e["type"] for e in pending] == ["transition_completed"]


def test_merge_is_not_a_real_place() -> None:
    """You cannot mark a merge node directly in initial marking; it's a
    read-only view."""
    f = Flow()
    f.place("p")
    f.net.add_merge(MergeNode("merged", inputs=("p",)))
    with pytest.raises(ValueError, match="unknown output place"):
        f.transition(
            "bad",
            consume=[consume("p", "x")],
            produce=[emit("merged", "x")],
        )


def test_merge_with_layout_is_returned() -> None:
    f = Flow()
    f.place("p")
    f.net.add_merge(MergeNode("m", label="M", inputs=("p",), layout=NodeLayout(x=10, y=20)))
    net = f.build()
    assert net.merges["m"].layout.x == 10
    assert net.merges["m"].label == "M"
    assert net.merges["m"].inputs == ("p",)


def test_merge_to_dict_roundtrip() -> None:
    m = MergeNode("m", label="M", inputs=("a", "b"))
    d = m.to_dict()
    assert d["id"] == "m"
    assert d["inputs"] == ["a", "b"]
    assert d["label"] == "M"


def test_merge_validation_rejects_unknown_input_place() -> None:
    """Adding a merge with a non-existent input place should fail."""
    f = Flow()
    f.place("p")
    with pytest.raises(ValueError, match="unknown place"):
        f.net.add_merge(MergeNode("m", inputs=("nonexistent",)))


def test_merge_validation_rejects_duplicate_id() -> None:
    """Adding two merges with the same id should fail."""
    f = Flow()
    f.place("p")
    f.net.add_merge(MergeNode("m", inputs=("p",)))
    with pytest.raises(ValueError, match="duplicate merge"):
        f.net.add_merge(MergeNode("m", inputs=("p",)))


def test_merge_fifo_across_two_inputs() -> None:
    """Tokens in the merge list appear in natural insertion order: all
    of input[0]'s tokens (FIFO within each place) then input[1]'s."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("dst")
    f.net.add_merge(MergeNode("m", inputs=("a", "b")))
    f.transition(
        "t",
        consume=[consume("m", "x")],
        produce=[emit("dst", "x")],
    )
    p_a = f.net.places["a"]
    p_b = f.net.places["b"]
    tok_a1 = Token(kind="a1")
    tok_a2 = Token(kind="a2")
    tok_b1 = Token(kind="b1")
    p_a.add(tok_a1); p_a.add(tok_a2); p_b.add(tok_b1)

    # Merge order: a1, a2, b1
    assert [t.kind for t in f.net.merges["m"].tokens] == ["a1", "a2", "b1"]

    eng = PetriEngine(f.build())
    # Consume first token — should be a1 (front of list)
    eng.fire("t", [tok_a1.id]); eng.tick()
    assert len(p_a.tokens) == 1 and p_a.tokens[0].kind == "a2"
    assert len(p_b.tokens) == 1 and p_b.tokens[0].kind == "b1"
    # Consume next — should be a2 (still front of a's remaining tokens)
    eng.fire("t", [tok_a2.id]); eng.tick()
    assert len(p_a.tokens) == 0
    # Consume last — should be b1
    eng.fire("t", [tok_b1.id]); eng.tick()
    assert len(p_b.tokens) == 0
    assert len(f.net.places["dst"].tokens) == 3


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
        static_phases=[Phase("run", 1)],
    )
    eng = PetriEngine(f.build())
    seed = Token(kind="part")
    eng.net.places["p"].add(seed)

    assert eng.net.places["p"].tokens[0].age(eng.clock) == 0
    eng.tick()
    assert eng.net.places["p"].tokens[0].age(eng.clock) == 1
    eng.tick()
    eng.tick()
    assert eng.net.places["p"].tokens[0].age(eng.clock) == 3
    # Identity preserved (birthday is immutable).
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
        static_phases=[Phase("run", 1)],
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
        static_phases=[Phase("run", 1)],
    )
    eng = PetriEngine(f.build())
    old_token = Token(kind="part")
    eng.net.places["p"].add(old_token)

    eng.fire("t")
    eng.tick()
    # Produced token has birthday set to completion tick.
    assert len(eng.net.places["q"].tokens) == 1
    assert eng.net.places["q"].tokens[0].age(eng.clock) == 0


# --------------------------------------------------------------------------- #
# Groups (visual-only containers)                                             #
# --------------------------------------------------------------------------- #

def test_group_defaults() -> None:
    g = Group("grp1")
    assert g.id == "grp1"
    assert g.label == ""
    assert g.children == []


def test_group_with_children() -> None:
    g = Group("cell", label="Cell A", children=["p1", "t1", "g_sub"])
    assert g.id == "cell"
    assert g.label == "Cell A"
    assert g.children == ["p1", "t1", "g_sub"]


def test_group_to_dict() -> None:
    g = Group("zone", label="Zone 1", children=["a", "b"])
    d = g.to_dict()
    assert d == {"id": "zone", "label": "Zone 1", "children": ["a", "b"]}


def test_group_in_net_to_dict() -> None:
    net = PetriNet("test")
    net.groups["g1"] = Group("g1", label="Group 1", children=["p1", "t1"])
    net.groups["g2"] = Group("g2", children=["g1"])
    d = net.to_dict()
    groups = d["groups"]
    assert len(groups) == 2
    assert groups[0] == {"id": "g1", "label": "Group 1", "children": ["p1", "t1"]}
    assert groups[1] == {"id": "g2", "label": "", "children": ["g1"]}


# --------------------------------------------------------------------------- #
# Macro transitions                                                            #
# --------------------------------------------------------------------------- #

def test_macro_transition_default_label() -> None:
    m = MacroTransition("m1")
    assert m.label == "m1"


def test_macro_transition_to_dict() -> None:
    m = MacroTransition("m", label="M", children=["a", "b"],
                         layout=NodeLayout(x=10, y=20))
    d = m.to_dict()
    assert d == {"id": "m", "label": "M", "children": ["a", "b"],
                 "layout": {"x": 10, "y": 20}}

def test_macro_transition_in_net_to_dict() -> None:
    net = PetriNet("test")
    net.macro_transitions["m1"] = MacroTransition("m1", children=["t1", "t2"])
    d = net.to_dict()
    assert "macro_transitions" in d
    assert len(d["macro_transitions"]) == 1
    assert d["macro_transitions"][0]["id"] == "m1"


def test_macro_transition_arcs_skip_children() -> None:
    """arcs() emits macro-level arcs instead of children arcs."""
    net = PetriNet("test")
    net.places["p1"] = Place("p1")
    net.places["p2"] = Place("p2")
    net.places["res"] = Place("res", resource_pool="robot")
    net.transitions["child"] = Transition(
        "child",
        consume=[InputArc(place="p1", bind="x"),
                 InputArc(place="res", bind="r")],
        produce=[OutputArc(place="p2", expr=Ref("x")),
                 OutputArc(place="res", expr=Ref("r"), is_return=True)],
    )
    net.macro_transitions["macro"] = MacroTransition(
        "macro", children=["child"],
    )
    arcs = net.arcs()

    # No arcs reference the child directly
    assert not any(a["src"] == "child" or a["dst"] == "child" for a in arcs)

    # Macro-level arcs present
    macro_in = [a for a in arcs if a["dst"] == "macro"]
    macro_out = [a for a in arcs if a["src"] == "macro"]
    assert len(macro_in) == 2  # p1, res
    assert len(macro_out) == 2  # p2, res

    # Resource arc marked correctly
    res_in = next(a for a in macro_in if a["src"] == "res")
    assert res_in["is_resource"] is True
    res_out = next(a for a in macro_out if a["dst"] == "res")
    assert res_out["is_resource"] is True
    assert res_out["is_return"] is True


def test_macro_transition_with_layout() -> None:
    net = PetriNet("test")
    net.macro_transitions["m"] = MacroTransition(
        "m", layout=NodeLayout(x=10, y=20),
    )
    moved = net.with_layout({"m": {"x": 99, "y": 100}})
    assert moved.macro_transitions["m"].layout.x == 99
    assert net.macro_transitions["m"].layout.x == 10  # original unchanged


# --------------------------------------------------------------------------- #
# Guarded output arcs — ?var / ?!var variable-presence syntax                 #
# --------------------------------------------------------------------------- #

def test_guard_question_produces_when_var_bound() -> None:
    """guard: ?part fires the arc only when part is in the binding."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("c")
    f.net.places["a"].add(pack({"part": Token(kind="thing", data={"val": 1})}))
    f.transition(
        "t",
        consume=[InputArc(place="a", bind="x", unpack={"part": "part"})],
        produce=[
            OutputArc(place="b", expr=Ref("x"), guard="?part"),
            OutputArc(place="c", expr=Ref("x"), guard="?!part"),
        ],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    assert len(f.net.places["b"].tokens) == 1  # ?part matched → arc fired
    assert len(f.net.places["c"].tokens) == 0


def test_guard_qnot_produces_when_var_unbound() -> None:
    """guard: ?!part fires the arc only when part is NOT in the binding."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("c")
    f.net.places["a"].add(Token(kind="plain"))
    f.transition(
        "t",
        consume=[InputArc(place="a", bind="x", unpack={"part": "part"}, optional_roles={"part"})],
        produce=[
            OutputArc(place="b", expr=Ref("x"), guard="?part"),
            OutputArc(place="c", expr=Ref("x"), guard="?!part"),
        ],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    assert len(f.net.places["b"].tokens) == 0  # part unbound
    assert len(f.net.places["c"].tokens) == 1  # ?!part matched


def test_guard_legacy_resource_id_still_works() -> None:
    """Plain guard: CNC_A still routes by resource ID."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("c")
    f.net.places["a"].add(pack({
        "part": Token(kind="part"),
        "cnc": ResourceToken(resource_type="CNC", resource_id="CNC_A"),
    }))
    f.transition(
        "t",
        consume=[InputArc(place="a", bind="x", unpack={"part": "part", "cnc": "cnc"})],
        produce=[
            OutputArc(place="b", expr=Pack(roles={"part": "part", "cnc": "cnc"}), guard="CNC_A"),
            OutputArc(place="c", expr=Pack(roles={"part": "part", "cnc": "cnc"}), guard="CNC_B"),
        ],
    )
    eng = PetriEngine(f.build())
    eng.fire("t"); eng.tick()
    assert len(f.net.places["b"].tokens) == 1
    assert len(f.net.places["c"].tokens) == 0


# --------------------------------------------------------------------------- #
# Transition conditions — ?var / !place disjunctive gates                     #
# --------------------------------------------------------------------------- #

def test_condition_empty_allows_always() -> None:
    """Default empty condition means always enabled."""
    f = Flow()
    f.place("a"); f.place("b")
    f.net.places["a"].add(Token(kind="x"))
    f.transition("t", consume=[consume("a", "x")], produce=[emit("b", "x")])
    eng = PetriEngine(f.build())
    assert eng.enabled_transitions()


def test_condition_question_var_present() -> None:
    """condition: ?part allows the binding when part is bound."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("c")
    f.net.places["a"].add(pack({"part": Token(kind="x")}))
    f.transition(
        "t",
        consume=[InputArc(place="a", bind="x", unpack={"part": "part"})],
        produce=[emit("b", "x")],
        condition="?part",
    )
    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) > 0
    eng.fire("t"); eng.tick()
    assert len(f.net.places["b"].tokens) == 1


def test_condition_question_var_absent_blocks() -> None:
    """condition: ?part blocks the binding when part is NOT bound."""
    f = Flow()
    f.place("a"); f.place("b")
    f.net.places["a"].add(Token(kind="plain"))
    f.transition(
        "t",
        consume=[InputArc(place="a", bind="x", unpack={"part": "part"}, optional_roles={"part"})],
        produce=[emit("b", "x")],
        condition="?part",
    )
    eng = PetriEngine(f.build())
    assert not eng.enabled_transitions()


def test_condition_bang_place_empty_allows() -> None:
    """condition: !source allows when place source is empty."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("source")
    # source is empty
    f.net.places["a"].add(Token(kind="x"))
    f.transition(
        "t",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        condition="!source",
    )
    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) > 0
    eng.fire("t"); eng.tick()
    assert len(f.net.places["b"].tokens) == 1


def test_condition_bang_place_has_tokens_blocks() -> None:
    """condition: !source blocks when place source has tokens."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("source")
    f.net.places["a"].add(Token(kind="x"))
    f.net.places["source"].add(Token(kind="y"))
    f.transition(
        "t",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        condition="!source",
    )
    eng = PetriEngine(f.build())
    assert not eng.enabled_transitions()


def test_condition_or_allows_when_any_term_true() -> None:
    """condition: ?rawpart | !source allows when either term is true."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("src")
    f.net.places["a"].add(pack({"rawpart": Token(kind="x")}))
    f.net.places["src"].add(Token(kind="blocker"))  # !src is false
    f.transition(
        "t",
        consume=[InputArc(place="a", bind="x", unpack={"rawpart": "rawpart"})],
        produce=[emit("b", "x")],
        condition="?rawpart | !src",
    )
    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) > 0  # ?rawpart is true


def test_pick_part_enabled_for_v1_semi() -> None:
    """pick_part fires for (V1 + semipart)."""
    f = Flow()
    f.place("station")
    f.place("holding")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    f.net.places["station"].add(pack({
        "vise": ResourceToken(resource_type="vise", resource_id="V1"),
        "semipart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])
    ResourcePool(f.net.places["gripper_free"], "gripper").create(["G1"])

    f.net.add_transition(Transition(
        id="pick_part",
        consume=[
            InputArc(place="station", bind="held",
                     unpack={"vise": "vise", "semipart": "semipart", "donepart": "donepart"},
                     optional_roles={"semipart", "donepart"}),
            InputArc(place="robot_free", bind="robot"),
            InputArc(place="gripper_free", bind="gripper"),
        ],
        produce=[
            OutputArc(place="station", expr=Pack(roles={"vise": "vise"})),
            OutputArc(place="holding", expr=Pack(roles={"gripper": "gripper", "semipart": "semipart", "donepart": "donepart"})),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("grasp", 1)],
        condition="$vise V1, ?semipart | $vise V2, ?donepart",
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 1
    eng.fire("pick_part"); eng.tick()
    assert len(f.net.places["holding"].tokens) == 1
    held = f.net.places["holding"].tokens[0]
    assert "semipart" in held.parts  # semi stored under semipart role
    assert "donepart" not in held.parts


def test_pick_part_enabled_for_v2_done() -> None:
    """pick_part fires for (V2 + donepart)."""
    f = Flow()
    f.place("station")
    f.place("holding")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    f.net.places["station"].add(pack({
        "vise": ResourceToken(resource_type="vise", resource_id="V2"),
        "donepart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])
    ResourcePool(f.net.places["gripper_free"], "gripper").create(["G1"])

    f.net.add_transition(Transition(
        id="pick_part",
        consume=[
            InputArc(place="station", bind="held",
                     unpack={"vise": "vise", "semipart": "semipart", "donepart": "donepart"},
                     optional_roles={"semipart", "donepart"}),
            InputArc(place="robot_free", bind="robot"),
            InputArc(place="gripper_free", bind="gripper"),
        ],
        produce=[
            OutputArc(place="station", expr=Pack(roles={"vise": "vise"})),
            OutputArc(place="holding", expr=Pack(roles={"gripper": "gripper", "semipart": "semipart", "donepart": "donepart"})),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("grasp", 1)],
        condition="$vise V1, ?semipart | $vise V2, ?donepart",
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 1
    eng.fire("pick_part"); eng.tick()
    held = f.net.places["holding"].tokens[0]
    assert "donepart" in held.parts  # done stored under donepart role
    assert "semipart" not in held.parts


def test_pick_part_blocked_for_v1_done() -> None:
    """pick_part does NOT fire for (V1 + donepart) — mismatched vise+role."""
    f = Flow()
    f.place("station")
    f.place("holding")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    f.net.places["station"].add(pack({
        "vise": ResourceToken(resource_type="vise", resource_id="V1"),
        "donepart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])
    ResourcePool(f.net.places["gripper_free"], "gripper").create(["G1"])

    f.net.add_transition(Transition(
        id="pick_part",
        consume=[
            InputArc(place="station", bind="held",
                     unpack={"vise": "vise", "semipart": "semipart", "donepart": "donepart"},
                     optional_roles={"semipart", "donepart"}),
            InputArc(place="robot_free", bind="robot"),
            InputArc(place="gripper_free", bind="gripper"),
        ],
        produce=[
            OutputArc(place="station", expr=Pack(roles={"vise": "vise"})),
            OutputArc(place="holding", expr=Pack(roles={"gripper": "gripper", "semipart": "semipart", "donepart": "donepart"})),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("grasp", 1)],
        condition="$vise V1, ?semipart | $vise V2, ?donepart",
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 0


def test_pick_part_blocked_for_v2_semi() -> None:
    """pick_part does NOT fire for (V2 + semipart) — mismatched vise+role."""
    f = Flow()
    f.place("station")
    f.place("holding")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    f.net.places["station"].add(pack({
        "vise": ResourceToken(resource_type="vise", resource_id="V2"),
        "semipart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])
    ResourcePool(f.net.places["gripper_free"], "gripper").create(["G1"])

    f.net.add_transition(Transition(
        id="pick_part",
        consume=[
            InputArc(place="station", bind="held",
                     unpack={"vise": "vise", "semipart": "semipart", "donepart": "donepart"},
                     optional_roles={"semipart", "donepart"}),
            InputArc(place="robot_free", bind="robot"),
            InputArc(place="gripper_free", bind="gripper"),
        ],
        produce=[
            OutputArc(place="station", expr=Pack(roles={"vise": "vise"})),
            OutputArc(place="holding", expr=Pack(roles={"gripper": "gripper", "semipart": "semipart", "donepart": "donepart"})),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("grasp", 1)],
        condition="$vise V1, ?semipart | $vise V2, ?donepart",
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 0


def test_place_held_requires_semipart_in_holding() -> None:
    """place_held only fires when holding has a semipart role."""
    f = Flow()
    f.place("station")
    f.place("holding")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    # Station has V2, holding has semipart (the normal semi path)
    f.net.places["station"].add(pack({
        "vise": ResourceToken(resource_type="vise", resource_id="V2"),
    }))
    f.net.places["holding"].add(pack({
        "gripper": ResourceToken(resource_type="gripper", resource_id="G1"),
        "semipart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])

    f.net.add_transition(Transition(
        id="place_held",
        consume=[
            InputArc(place="holding", bind="held",
                     unpack={"gripper": "gripper", "semipart": "part"}),
            InputArc(place="station", bind="base",
                     unpack={"vise": "vise", "part": "part", "semipart": "part", "donepart": "part"},
                     optional_roles={"part", "semipart", "donepart"}),
            InputArc(place="robot_free", bind="robot"),
        ],
        produce=[
            OutputArc(place="station", expr=Pack(roles={"vise": "vise", "semipart": "part"})),
            OutputArc(place="gripper_free", expr=Ref("gripper"), is_return=True),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("move", 1)],
        condition="$vise V2",
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 1  # semipart present
    eng.fire("place_held"); eng.tick()
    assert len(f.net.places["gripper_free"].tokens) == 1  # gripper returned


def test_place_held_blocked_when_only_donepart_in_holding() -> None:
    """place_held does NOT fire when holding only has donepart (no semipart)."""
    f = Flow()
    f.place("station")
    f.place("holding")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    # Station has V2, holding has donepart (done path — should route to place_done)
    f.net.places["station"].add(pack({
        "vise": ResourceToken(resource_type="vise", resource_id="V2"),
    }))
    f.net.places["holding"].add(pack({
        "gripper": ResourceToken(resource_type="gripper", resource_id="G1"),
        "donepart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])

    f.net.add_transition(Transition(
        id="place_held",
        consume=[
            InputArc(place="holding", bind="held",
                     unpack={"gripper": "gripper", "semipart": "part"}),
            InputArc(place="station", bind="base",
                     unpack={"vise": "vise", "part": "part", "semipart": "part", "donepart": "part"},
                     optional_roles={"part", "semipart", "donepart"}),
            InputArc(place="robot_free", bind="robot"),
        ],
        produce=[
            OutputArc(place="station", expr=Pack(roles={"vise": "vise", "semipart": "part"})),
            OutputArc(place="gripper_free", expr=Ref("gripper"), is_return=True),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("move", 1)],
        condition="$vise V2",
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 0  # no semipart in holding


def _attribute_gate_net(state: str | None = None, extra: dict | None = None) -> PetriEngine:
    """A single machine place holding a composite {part} with the given
    state/extra data, gated by a condition. Returns (engine, transition)."""
    data = {}
    if state is not None:
        data["state"] = state
    if extra:
        data.update(extra)
    f = Flow()
    f.place("machine")
    f.net.places["machine"].add(pack({"part": Token(kind="part", data=data)}))
    f.net.add_transition(Transition(
        id="t",
        consume=[InputArc(place="machine", bind="m",
                          unpack={"part": "part"},
                          optional_roles={"part"})],
        produce=[OutputArc(place="machine", expr=Pack(roles={"part": "part"}))],
    ))
    return PetriEngine(f.build())


def test_condition_attr_state_matches_semi() -> None:
    eng = _attribute_gate_net(state="semi")
    eng.net.transitions["t"].condition = "?machine.part.state=semi"
    assert len(eng.enabled_transitions()) == 1


def test_condition_attr_state_rejects_other_state() -> None:
    eng = _attribute_gate_net(state="semi")
    eng.net.transitions["t"].condition = "?machine.part.state=done"
    assert len(eng.enabled_transitions()) == 0


def test_condition_attr_state_negated() -> None:
    eng = _attribute_gate_net(state="raw")
    eng.net.transitions["t"].condition = "?!machine.part.state=semi"
    assert len(eng.enabled_transitions()) == 1
    eng2 = _attribute_gate_net(state="semi")
    eng2.net.transitions["t"].condition = "?!machine.part.state=semi"
    assert len(eng2.enabled_transitions()) == 0


def test_condition_attr_state_false_when_part_absent() -> None:
    eng = _attribute_gate_net(state=None)
    eng.net.transitions["t"].condition = "?machine.part.state=semi"
    assert len(eng.enabled_transitions()) == 0


def test_condition_attr_generic_not_hardcoded_to_state() -> None:
    eng = _attribute_gate_net(extra={"tolerance": "0.5"})
    eng.net.transitions["t"].condition = "?machine.part.tolerance=0.5"
    assert len(eng.enabled_transitions()) == 1
    eng2 = _attribute_gate_net(extra={"tolerance": "0.1"})
    eng2.net.transitions["t"].condition = "?machine.part.tolerance=0.5"
    assert len(eng2.enabled_transitions()) == 0


def test_condition_attr_negated_generic() -> None:
    eng = _attribute_gate_net(extra={"machine": "CNC_A"})
    eng.net.transitions["t"].condition = "?!machine.part.machine=CNC_A"
    assert len(eng.enabled_transitions()) == 0
    eng2 = _attribute_gate_net(extra={"machine": "CNC_B"})
    eng2.net.transitions["t"].condition = "?!machine.part.machine=CNC_A"
    assert len(eng2.enabled_transitions()) == 1


def _held_parts_net(*parts: dict) -> PetriEngine:
    """`holding` holds one composite {gripper, part} per part spec; a single
    transition consumes one holding token plus the robot."""
    f = Flow()
    f.place("holding")
    f.place("output")
    f.place("robot_free", resource_pool="robot")
    for i, data in enumerate(parts, 1):
        f.net.places["holding"].add(pack({
            "gripper": ResourceToken(resource_type="gripper", resource_id=f"G{i}"),
            "part": Token(kind="part", data=data),
        }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])
    f.net.add_transition(Transition(
        id="t",
        consume=[
            InputArc(place="holding", bind="held",
                     unpack={"gripper": "gripper", "part": "part"}),
            InputArc(place="robot_free", bind="robot"),
        ],
        produce=[
            OutputArc(place="output", expr=Ref("part")),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("out", 1)],
    ))
    return PetriEngine(f.build())


def test_binding_attr_state_restricts_consumed_token() -> None:
    """$part.state=done binds only the done holding token, never the semi."""
    eng = _held_parts_net({"state": "semi"}, {"state": "done"})
    eng.net.transitions["t"].condition = "$part.state=done"
    enabled = eng.enabled_transitions()
    assert len(enabled) == 1
    (consumed, binding) = enabled[0][1][0]
    assert binding["part"].data["state"] == "done"
    eng.fire("t", [tok.id for tok in consumed]); eng.tick()
    assert [p.data["state"] for p in eng.net.places["output"].tokens] == ["done"]
    assert [p.parts["part"].data["state"]
            for p in eng.net.places["holding"].tokens] == ["semi"]


def test_binding_attr_state_fire_rejects_wrong_token() -> None:
    """fire() refuses to consume the semi token under a done gate."""
    eng = _held_parts_net({"state": "semi"}, {"state": "done"})
    eng.net.transitions["t"].condition = "$part.state=done"
    semi = next(t for t in eng.net.places["holding"].tokens
                if t.parts["part"].data["state"] == "semi")
    robot = eng.net.places["robot_free"].tokens[0]
    with pytest.raises(RuntimeError, match="not enabled"):
        eng.fire("t", [semi.id, robot.id])


def test_binding_attr_state_unbound_var_disables() -> None:
    eng = _held_parts_net({"state": "semi"})
    eng.net.transitions["t"].condition = "$missing.state=semi"
    assert len(eng.enabled_transitions()) == 0


def test_binding_attr_generic_not_hardcoded_to_state() -> None:
    eng = _held_parts_net({"tolerance": "0.5"}, {"tolerance": "0.1"})
    eng.net.transitions["t"].condition = "$part.tolerance=0.5"
    enabled = eng.enabled_transitions()
    assert len(enabled) == 1
    assert enabled[0][1][0][1]["part"].data["tolerance"] == "0.5"


def test_binding_attr_state_vs_place_level_existential() -> None:
    """The ? place form stays existential: with [semi, done] both holding
    tokens bind; only $part.state pins the check to the consumed token."""
    eng = _held_parts_net({"state": "semi"}, {"state": "done"})
    eng.net.transitions["t"].condition = "?holding.part.state=done"
    assert len(eng.enabled_transitions()[0][1]) == 2


def test_binding_attr_identity_form_still_works() -> None:
    """$var ID keeps its resource-identity meaning."""
    f = Flow()
    f.place("machine")
    f.net.places["machine"].add(pack({
        "vise": ResourceToken(resource_type="vise", resource_id="V2"),
    }))
    f.net.add_transition(Transition(
        id="t",
        consume=[InputArc(place="machine", bind="m",
                          unpack={"vise": "vise"})],
        produce=[OutputArc(place="machine", expr=Ref("m"))],
    ))
    eng = PetriEngine(f.build())
    eng.net.transitions["t"].condition = "$vise V2"
    assert len(eng.enabled_transitions()) == 1
    eng.net.transitions["t"].condition = "$vise V1"
    assert len(eng.enabled_transitions()) == 0


def test_place_done_requires_donepart_in_holding() -> None:
    """place_done only fires when holding has a donepart role."""
    f = Flow()
    f.place("holding")
    f.place("output")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    f.net.places["holding"].add(pack({
        "gripper": ResourceToken(resource_type="gripper", resource_id="G1"),
        "donepart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])

    f.net.add_transition(Transition(
        id="place_done",
        consume=[
            InputArc(place="holding", bind="held",
                     unpack={"gripper": "gripper", "donepart": "part"}),
            InputArc(place="robot_free", bind="robot"),
        ],
        produce=[
            OutputArc(place="output", expr=Ref("part")),
            OutputArc(place="gripper_free", expr=Ref("gripper"), is_return=True),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("output", 1)],
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 1
    eng.fire("place_done"); eng.tick()
    assert len(f.net.places["output"].tokens) == 1
    assert len(f.net.places["gripper_free"].tokens) == 1


def test_place_done_blocked_when_only_semipart_in_holding() -> None:
    """place_done does NOT fire when holding only has semipart."""
    f = Flow()
    f.place("holding")
    f.place("output")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    f.net.places["holding"].add(pack({
        "gripper": ResourceToken(resource_type="gripper", resource_id="G1"),
        "semipart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])

    f.net.add_transition(Transition(
        id="place_done",
        consume=[
            InputArc(place="holding", bind="held",
                     unpack={"gripper": "gripper", "donepart": "part"}),
            InputArc(place="robot_free", bind="robot"),
        ],
        produce=[
            OutputArc(place="output", expr=Ref("part")),
            OutputArc(place="gripper_free", expr=Ref("gripper"), is_return=True),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("output", 1)],
    ))

    eng = PetriEngine(f.build())
    assert len(eng.enabled_transitions()) == 0  # no donepart in holding


def test_place_done_consumes_from_holding_not_station() -> None:
    """place_done consumes from holding — station token stays intact."""
    f = Flow()
    f.place("station")
    f.place("holding")
    f.place("output")
    f.place("robot_free", resource_pool="robot")
    f.place("gripper_free", resource_pool="gripper")

    # Station has just a vise (part already stripped by pick_part)
    station_tok = pack({"vise": ResourceToken(resource_type="vise", resource_id="V2")})
    f.net.places["station"].add(station_tok)
    f.net.places["holding"].add(pack({
        "gripper": ResourceToken(resource_type="gripper", resource_id="G1"),
        "donepart": Token(kind="part"),
    }))
    ResourcePool(f.net.places["robot_free"], "robot").create(["R1"])

    f.net.add_transition(Transition(
        id="place_done",
        consume=[
            InputArc(place="holding", bind="held",
                     unpack={"gripper": "gripper", "donepart": "part"}),
            InputArc(place="robot_free", bind="robot"),
        ],
        produce=[
            OutputArc(place="output", expr=Ref("part")),
            OutputArc(place="gripper_free", expr=Ref("gripper"), is_return=True),
            OutputArc(place="robot_free", expr=Ref("robot"), is_return=True),
        ],
        static_phases=[Phase("output", 1)],
    ))

    eng = PetriEngine(f.build())
    eng.fire("place_done"); eng.tick()
    # Station token undisturbed
    assert len(f.net.places["station"].tokens) == 1
    assert f.net.places["station"].tokens[0].id == station_tok.id


def test_condition_or_blocks_when_all_terms_false() -> None:
    """condition: ?rawpart | !src blocks when both terms false."""
    f = Flow()
    f.place("a"); f.place("b"); f.place("src")
    f.net.places["a"].add(Token(kind="x"))
    f.net.places["src"].add(Token(kind="y"))
    f.transition(
        "t",
        consume=[InputArc(place="a", bind="x", unpack={"rawpart": "rawpart"}, optional_roles={"rawpart"})],
        produce=[emit("b", "x")],
        condition="?rawpart | !src",
    )
    eng = PetriEngine(f.build())
    assert not eng.enabled_transitions()  # ?rawpart false, !src false


# --------------------------------------------------------------------------- #
# Goal decision table (latched, trigger-expiry)                               #
# --------------------------------------------------------------------------- #

def _goal_net() -> PetriNet:
    """src → dst move gated on @goal VALUE, plus a two-rule goal table."""
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition(
        "move",
        consume=[consume("src", "x")],
        produce=[emit("dst", "x")],
        condition="@goal VALUE",
    )
    net = f.build()
    net.goals = [GoalRule(when="src", goal="VALUE")]
    return net


def test_goal_latches_from_table_when_no_goal() -> None:
    net = _goal_net()
    net.places["src"].add(Token(kind="part"))
    eng = PetriEngine(net)
    assert [t.id for t, _ in eng.enabled_transitions()] == ["move"]
    assert eng.goal == "VALUE"


def test_goal_first_match_wins() -> None:
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal A | @goal B")
    net = f.build()
    net.goals = [
        GoalRule(when="src", goal="A"),
        GoalRule(when="src", goal="B"),
    ]
    net.places["src"].add(Token(kind="part"))
    eng = PetriEngine(net)
    assert eng.enabled_transitions()
    assert eng.goal == "A"


def test_goal_trigger_expiry_clears_when_when_stops_holding() -> None:
    net = _goal_net()
    net.places["src"].add(Token(kind="part"))
    eng = PetriEngine(net)
    assert eng.enabled_transitions()
    assert eng.goal == "VALUE"
    eng.fire("move"); eng.tick()
    assert net.places["src"].tokens == []
    assert not eng.enabled_transitions()
    assert eng.goal is None


def test_goal_table_consulted_only_when_no_goal_latched() -> None:
    """A latched goal is not re-derived while its when still holds, even if a
    later rule would now match."""
    f = Flow()
    f.place("src"); f.place("alt"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal A")
    f.transition("altmove", consume=[consume("alt", "y")], produce=[emit("dst", "y")],
                 condition="@goal B")
    net = f.build()
    net.goals = [
        GoalRule(when="src", goal="A"),
        GoalRule(when="alt", goal="B"),
    ]
    net.places["src"].add(Token(kind="part"))
    net.places["alt"].add(Token(kind="part"))
    eng = PetriEngine(net)
    assert eng.enabled_transitions()
    assert eng.goal == "A"
    assert [t.id for t, _ in eng.enabled_transitions()] == ["move"]


def test_reading_enabled_transitions_does_not_move_the_goal_latch() -> None:
    """Reads are reads: which transitions are enabled must not depend on how
    many times the state has been observed. When one mutation expires a rule
    and another rule now holds, the latch converges in that mutation — two
    identical reads afterwards see the identical enabled set."""
    f = Flow()
    f.place("src"); f.place("alt"); f.place("dst")
    f.transition("ta", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal A")
    f.transition("tb", consume=[consume("alt", "y")], produce=[emit("dst", "y")],
                 condition="@goal B")
    net = f.build()
    net.goals = [
        GoalRule(when="src", goal="A"),
        GoalRule(when="alt", goal="B"),
    ]
    net.places["src"].add(Token(kind="part"))
    net.places["alt"].add(Token(kind="part"))
    eng = PetriEngine(net)
    assert eng.goal == "A"

    eng.fire("ta")                     # consumes src → rule A expires, B holds
    assert eng.goal == "B"             # converged in the mutation itself
    first = [t.id for t, _ in eng.enabled_transitions()]
    second = [t.id for t, _ in eng.enabled_transitions()]
    assert first == second == ["tb"]
    assert eng.goal == "B"


def test_goal_override_bypasses_gate_but_not_latch() -> None:
    net = _goal_net()
    net.places["src"].add(Token(kind="part"))
    eng = PetriEngine(net)
    eng.set_goal_override(True)
    assert eng.goal_override is True
    assert [t.id for t, _ in eng.enabled_transitions()] == ["move"]
    assert eng.goal == "VALUE"


def test_goal_override_enables_when_goal_none() -> None:
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal VALUE")
    net = f.build()
    net.goals = [GoalRule(when="src", goal="VALUE")]
    net.places["src"].add(Token(kind="part"))
    eng = PetriEngine(net)
    eng.set_goal_override(True)
    eng._goal = None
    eng._goal_rule_idx = None
    assert [t.id for t, _ in eng.enabled_transitions()] == ["move"]


def test_no_goals_block_means_goal_never_latches() -> None:
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="src")
    net = f.build()
    net.places["src"].add(Token(kind="part"))
    eng = PetriEngine(net)
    assert [t.id for t, _ in eng.enabled_transitions()] == ["move"]
    assert eng.goal is None


def test_validation_rejects_unknown_goal_reference() -> None:
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal NOPE")
    net = f.build()
    net.goals = [GoalRule(when="src", goal="VALUE")]
    with pytest.raises(ValueError, match="unknown goal"):
        PetriEngine(net)


def test_validation_rejects_unreferenced_goal_value() -> None:
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal VALUE")
    net = f.build()
    net.goals = [
        GoalRule(when="src", goal="VALUE"),
        GoalRule(when="src", goal="UNUSED"),
    ]
    with pytest.raises(ValueError, match="no transition gated"):
        PetriEngine(net)


def test_validation_rejects_binding_var_in_rule_when() -> None:
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal VALUE")
    net = f.build()
    net.goals = [GoalRule(when="?x", goal="VALUE")]
    with pytest.raises(ValueError, match="binding variable"):
        PetriEngine(net)


def test_validation_rejects_unknown_place_in_rule_when() -> None:
    f = Flow()
    f.place("src"); f.place("dst")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="@goal VALUE")
    net = f.build()
    net.goals = [GoalRule(when="ghost", goal="VALUE")]
    with pytest.raises(ValueError, match="unknown place"):
        PetriEngine(net)


# --------------------------------------------------------------------------- #
# Global place.role=ID term                                                   #
# --------------------------------------------------------------------------- #

def _role_net(condition: str) -> PetriNet:
    f = Flow()
    f.place("src"); f.place("station"); f.place("dst")
    f.transition("t", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition=condition)
    return f.build()


def test_place_role_identity_matches() -> None:
    net = _role_net("?station.vise=V1")
    net.places["src"].add(Token(kind="part"))
    net.places["station"].add(pack({"vise": ResourceToken(resource_type="vise", resource_id="V1")}))
    eng = PetriEngine(net)
    assert [t.id for t, _ in eng.enabled_transitions()] == ["t"]


def test_place_role_identity_mismatch_blocks() -> None:
    net = _role_net("?station.vise=V1")
    net.places["src"].add(Token(kind="part"))
    net.places["station"].add(pack({"vise": ResourceToken(resource_type="vise", resource_id="V2")}))
    eng = PetriEngine(net)
    assert not eng.enabled_transitions()


def test_place_role_any_identity_matches() -> None:
    net = _role_net("?station.vise")
    net.places["src"].add(Token(kind="part"))
    net.places["station"].add(pack({"vise": ResourceToken(resource_type="vise", resource_id="V2")}))
    eng = PetriEngine(net)
    assert [t.id for t, _ in eng.enabled_transitions()] == ["t"]


def test_place_role_negated_identity_blocks() -> None:
    net = _role_net("?!station.vise=V1")
    net.places["src"].add(Token(kind="part"))
    net.places["station"].add(pack({"vise": ResourceToken(resource_type="vise", resource_id="V1")}))
    eng = PetriEngine(net)
    assert not eng.enabled_transitions()


def test_place_role_empty_place_blocks() -> None:
    net = _role_net("?station.vise=V1")
    net.places["src"].add(Token(kind="part"))
    eng = PetriEngine(net)
    assert not eng.enabled_transitions()


# --------------------------------------------------------------------------- #
# $var device references — the resource lease names the endpoint              #
# --------------------------------------------------------------------------- #

def _gripper_lease(device="gripper1"):
    from petri.tokens import ResourceToken
    return ResourceToken(
        resource_type="gripper", resource_id="G1", data={"device": device},
    )


def test_bind_phase_resolves_device_from_the_leased_token():
    """`device: $gripper` dispatches to whichever gripper the net allocated,
    so there is only ever one allocator for the resource."""
    from petri.net import DeviceCommand, Phase
    
    phase = Phase(
        name="$gripper.grasp", duration=1,
        command=DeviceCommand("$gripper", "grasp", {"force": 40}),
    )
    bound = phase.bind({"gripper": _gripper_lease("gripper2")})

    assert bound.command.device_id == "gripper2"
    assert bound.command.name == "grasp"
    assert bound.command.args == {"force": 40}   # args ride along untouched
    assert bound.name == "gripper2.grasp"        # auto-derived name follows


def test_bind_phase_passes_through_literal_and_commandless_phases():
    from petri.net import DeviceCommand, Phase
    
    literal = Phase("machine.run", command=DeviceCommand("machine", "run"))
    plain = Phase("soak", duration=3)
    assert literal.bind({}) is literal
    assert plain.bind({}) is plain


def test_bind_phase_rejects_an_unbound_or_deviceless_variable():
    """Naming a device the net did not allocate is a declaration error, not a
    silent dispatch to the wrong endpoint."""
    from petri.tokens import Token
    from petri.net import DeviceCommand, Phase
    
    phase = Phase("$gripper.grasp", command=DeviceCommand("$gripper", "grasp"))

    with pytest.raises(ValueError, match="binds no variable 'gripper'"):
        phase.bind({"robot": _gripper_lease()})

    with pytest.raises(ValueError, match="declares no 'device'"):
        phase.bind({"gripper": Token(kind="part")})


def test_snapshot_tolerates_instances_changing_while_it_iterates() -> None:
    """Snapshot readers do not hold the session lock: a device command can
    complete on the event loop and prune an instance mid-snapshot. Iterating
    the live dict raised "dictionary changed size during iteration"."""
    f = Flow()
    f.place("a"); f.place("b")
    f.transition(
        "wash",
        consume=[consume("a", "x")],
        produce=[emit("b", "x")],
        static_phases=[Phase("soak", 3)],
    )
    for _ in range(3):
        f.net.places["a"].add(Token())
    eng = PetriEngine(f.build())
    live = [eng.fire("wash") for _ in range(3)]

    # Simulate a concurrent completion landing while the snapshot is built.
    victim = live[-1]
    original = live[0].to_dict

    def evicting(**kw):
        eng.instances.pop(victim.id, None)
        live[0].to_dict = original          # only perturb once
        return original(**kw)

    live[0].to_dict = evicting
    snap = eng.snapshot()                   # must not raise

    assert victim.id not in eng.instances
    assert len(snap["instances"]) == 3      # the pre-copy view stays coherent


def test_bind_resolves_var_references_in_command_args() -> None:
    """A lease names its endpoint wherever it is referred to: `device:
    $gripper` is which gripper to actuate, `tcp: $gripper` is which
    gripper's tool point to position."""
    from petri.tokens import ResourceToken

    phase = Phase(
        name="arm.moveL",
        command=DeviceCommand("arm", "moveL", {"target": "source",
                                               "tcp": "$gripper"}),
    )
    lease = ResourceToken(resource_type="gripper", resource_id="G2",
                          data={"device": "gripper2"})

    bound = phase.bind({"gripper": lease})

    assert bound.command.device_id == "arm"          # literal, untouched
    assert bound.command.args == {"target": "source", "tcp": "gripper2"}
    assert bound.name == "arm.moveL"                 # device unchanged, so is the name


def test_bind_rejects_an_unresolvable_arg_reference() -> None:
    phase = Phase("arm.moveL", command=DeviceCommand("arm", "moveL",
                                                     {"tcp": "$gripper"}))
    with pytest.raises(ValueError, match="binds no variable 'gripper'"):
        phase.bind({})


# --------------------------------------------------------------------------- #
# Completion is all or nothing                                                #
# --------------------------------------------------------------------------- #

def test_a_failed_output_leaves_the_marking_untouched() -> None:
    """Completion builds every output before depositing any: a missing
    optional part raised half-way and left the first output produced."""
    f = Flow()
    f.place("src"); f.place("p1"); f.place("p2")
    f.net.add_transition(Transition(
        "split",
        consume=[InputArc("src", "x", unpack={"part": "part"},
                          optional_roles={"part"})],
        produce=[OutputArc("p1", Ref("x")), OutputArc("p2", Ref("x.part"))],
        static_phases=(Phase("run", 1),),
    ))
    f.net.places["src"].add(Token())         # no `part` inside
    eng = PetriEngine(f.build())
    eng.fire("split")
    with pytest.raises(KeyError):
        eng.tick()
    assert f.net.places["p1"].tokens == []
    assert f.net.places["p2"].tokens == []


# --------------------------------------------------------------------------- #
# Capacity is an enabling rule, not a crash                                   #
# --------------------------------------------------------------------------- #

def _one_step_net(src_tokens: int = 1, *, dst_capacity=None) -> Flow:
    f = Flow()
    f.place("src"); f.place("dst", capacity=dst_capacity)
    f.transition(
        "work",
        consume=[consume("src", "x")],
        produce=[emit("dst", "x")],
        static_phases=[Phase("run", 2)],
    )
    for _ in range(src_tokens):
        f.net.places["src"].add(Token())
    return f


def test_capacity_counts_outputs_that_running_instances_will_deposit() -> None:
    """Two firings into a capacity-1 place both saw it empty at fire time;
    the second completion then raised OverflowError on every tick."""
    f = _one_step_net(src_tokens=2, dst_capacity=1)
    eng = PetriEngine(f.build())
    eng.fire("work")
    assert eng.enabled_transitions() == []  # dst's one slot is promised
    eng.tick(); eng.tick()
    assert len(f.net.places["dst"].tokens) == 1
    assert eng.enabled_transitions() == []  # and now it is full


def test_consuming_from_a_full_bounded_place_frees_its_slot() -> None:
    """A transition that takes from and puts back into the same capacity-1
    place (rework in a fixture) must stay enabled."""
    f = Flow()
    f.place("station", capacity=1)
    f.transition("rework", consume=[consume("station", "x")],
                 produce=[emit("station", "x")], static_phases=[Phase("run", 1)])
    f.net.places["station"].add(Token())
    eng = PetriEngine(f.build())
    assert [t.id for t, _ in eng.enabled_transitions()] == ["rework"]
    eng.fire("rework")
    eng.tick()
    assert len(f.net.places["station"].tokens) == 1


# --------------------------------------------------------------------------- #
# Failure: a failed instance holds its tokens until the operator decides      #
# --------------------------------------------------------------------------- #

def test_a_failed_instance_holds_its_tokens_so_it_cannot_refire() -> None:
    """After a failed command nobody knows where the part is. Handing its
    token back would assert it never moved — and re-enable the transition,
    so an Auto pump retried the failure every tick, forever."""
    f = _one_step_net()
    eng = PetriEngine(f.build())
    inst = eng.fire("work")
    eng.fail(inst.id, "collision")
    assert f.net.places["src"].tokens == []
    assert eng.enabled_transitions() == []
    assert eng.instances[inst.id].state.value == "failed"


def test_return_tokens_restores_the_marking_and_resolves_the_instance() -> None:
    f = _one_step_net()
    tok = f.net.places["src"].tokens[0]
    eng = PetriEngine(f.build())
    inst = eng.fire("work")
    eng.fail(inst.id, "collision")
    eng.return_tokens(inst.id)
    assert [t.id for t in f.net.places["src"].tokens] == [tok.id]
    assert inst.id not in eng.instances
    assert eng.events[-1].type == "tokens_returned"
    assert [t.id for t, _ in eng.enabled_transitions()] == ["work"]


def test_return_tokens_refuses_an_instance_that_has_not_failed() -> None:
    f = _one_step_net()
    eng = PetriEngine(f.build())
    inst = eng.fire("work")
    with pytest.raises(RuntimeError, match="has not failed"):
        eng.return_tokens(inst.id)
    assert inst.state.value == "running"


def test_return_tokens_is_all_or_nothing_when_a_place_has_filled() -> None:
    """The place a token came from may have filled up while the failed
    instance held it. Returning must refuse before any token moves."""
    f = Flow()
    f.place("slot", capacity=1); f.place("other"); f.place("dst")
    f.transition("take", consume=[consume("slot", "x")],
                 produce=[emit("dst", "x")], static_phases=[Phase("run", 2)])
    f.transition("refill", consume=[consume("other", "y")],
                 produce=[emit("slot", "y")], static_phases=[Phase("run", 0)])
    f.net.places["slot"].add(Token())
    f.net.places["other"].add(Token())
    eng = PetriEngine(f.build())
    taken = eng.fire("take")
    eng.fail(taken.id, "dropped")
    eng.fire("refill")                      # the slot is full again
    with pytest.raises(RuntimeError, match="no room"):
        eng.return_tokens(taken.id)
    assert len(f.net.places["slot"].tokens) == 1
    assert taken.id in eng.instances


# --------------------------------------------------------------------------- #
# Every condition term names something that exists                            #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("condition, message", [
    ("?!staton.part", "unknown place 'staton'"),   # held forever before
    ("?staton.part", "unknown place 'staton'"),
    ("!staton", "unknown place 'staton'"),
    ("staton", "unknown place 'staton'"),
    ("?ghost", "unbound variable 'ghost'"),
    ("$ghost.state=raw", "unbound variable 'ghost'"),
    ("$x", "neither"),
    ("src, , dst", "empty term"),
])
def test_a_condition_naming_nothing_real_is_rejected(condition, message) -> None:
    f = Flow()
    f.place("src"); f.place("dst"); f.place("station")
    f.transition("move", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition=condition)
    with pytest.raises(ValueError, match=message):
        PetriEngine(f.build())


def test_a_condition_on_real_places_and_bound_vars_is_accepted() -> None:
    f = Flow()
    f.place("src"); f.place("dst"); f.place("station")
    f.transition(
        "move", consume=[consume("src", "x", unpack=["part"])],
        produce=[emit("dst", "x")],
        condition="?!station.part, !dst, src, ?part, $part.state=raw | $x R1",
    )
    PetriEngine(f.build())


def test_pending_outputs_are_what_running_instances_will_deposit() -> None:
    """The marking a controller must plan against includes what is already
    on its way: a running instance's outputs, before it completes."""
    f = _one_step_net(src_tokens=2)
    tok = f.net.places["src"].tokens[0]
    eng = PetriEngine(f.build())
    assert eng.pending_outputs() == []
    eng.fire("work", [tok.id])
    assert [(pid, t.id) for pid, t in eng.pending_outputs()] == [("dst", tok.id)]
    eng.tick(); eng.tick()
    assert eng.pending_outputs() == []
    assert [t.id for t in f.net.places["dst"].tokens] == [tok.id]


def test_holds_evaluates_a_global_predicate_on_the_marking() -> None:
    f = Flow()
    f.place("station"); f.place("dst")
    f.net.places["station"].add(pack({"vise": ResourceToken(resource_type="vise", resource_id="V1")}))
    eng = PetriEngine(f.build())
    assert eng.holds("?station.vise=V1")
    assert not eng.holds("?station.vise=V2 | dst")
    assert eng.holds("!dst, ?!station.part")
    with pytest.raises(ValueError, match="unknown place 'staton'"):
        eng.holds("?staton.vise")
    with pytest.raises(ValueError, match="binding variable"):
        eng.holds("?x")


def test_an_engine_can_run_without_history_frames() -> None:
    f = _one_step_net()
    eng = PetriEngine(f.build(), history=False)
    eng.fire("work"); eng.tick(); eng.tick()
    assert len(f.net.places["dst"].tokens) == 1
    assert [e.type for e in eng.events] == ["transition_fired", "transition_completed"]
    with pytest.raises(IndexError, match="keeps no history"):
        eng.history_frame(0)


def test_part_states_follow_the_nets_state_tables() -> None:
    """The UI shades parts by state, darkest first; the order is the net's."""
    from petri.scenarios import list_scenarios, load_scenario

    assert load_scenario(list_scenarios()["torquestation_goals"]).part_states() == [
        "raw", "semi", "done"]
    assert load_scenario(list_scenarios()["machine_tending"]).part_states() == []
    net = load_scenario(list_scenarios()["torquestation_goals"])
    assert net.to_dict()["part_states"] == ["raw", "semi", "done"]


def test_peek_says_what_choose_will_pick_without_moving_on() -> None:
    f = _one_step_net(src_tokens=1)
    f.place("other")
    f.transition("two", consume=[consume("other", "y")], produce=[emit("dst", "y")])
    f.net.places["other"].add(Token())
    eng = PetriEngine(f.build())
    enabled = eng.enabled_transitions()
    rr = RoundRobin()
    assert rr.peek(enabled)[0].id == rr.peek(enabled)[0].id == "work"   # peeking moves nothing
    assert rr.choose(enabled)[0].id == "work"
    assert rr.peek(enabled)[0].id == rr.choose(enabled)[0].id == "two"
    assert FirstAvailable().peek(enabled)[0].id == "work"
    assert RandomChoice(0).peek(enabled) is None                           # cannot be known ahead
    assert RandomChoice(0).peek(enabled[:1])[0].id == "work"              # one option is no choice


def test_a_condition_names_its_places_negated_or_not() -> None:
    from petri.net import condition_places

    assert condition_places("door_closed, !arm_in, $part.state=raw") == [
        ("door_closed", False), ("arm_in", True)]
    assert condition_places("?station.vise=V2 | ?!station.part, ?part, @goal FEED") == [
        ("station", False), ("station", True)]


def test_a_condition_is_drawn_as_read_and_inhibitor_arcs() -> None:
    """A condition takes no token; the graph still shows what it tests."""
    net = PetriNet("test")
    for pid in ("src", "dst", "door", "arm"):
        net.places[pid] = Place(pid)
    net.transitions["t"] = Transition(
        "t", condition="door, !arm",
        consume=[InputArc(place="src", bind="x")], produce=[OutputArc(place="dst", expr=Ref("x"))])
    kinds = {(a["src"], a["kind"]) for a in net.arcs() if a["dst"] == "t"}
    assert kinds == {("src", "in"), ("door", "read"), ("arm", "inhibit")}


# --------------------------------------------------------------------------- #
# What a move needs, met or not: why a move that is not enabled waits         #
# --------------------------------------------------------------------------- #

def test_needs_says_room_is_missing_once_the_one_slot_is_promised() -> None:
    f = _one_step_net(src_tokens=2, dst_capacity=1)
    eng = PetriEngine(f.build())
    eng.fire("work")
    assert eng.needs(eng.net.transitions["work"]) == {
        "take": [{"place": "src", "met": True}],
        "when": [],
        "room": [{"place": "dst", "met": False}],
    }


def test_needs_judges_a_token_condition_only_with_a_token_to_take() -> None:
    f = Flow()
    f.place("src"); f.place("lamp"); f.place("dst")
    f.transition("work", consume=[consume("src", "x")], produce=[emit("dst", "x")],
                 condition="lamp, $x.state=raw | !lamp")
    eng = PetriEngine(f.build())
    work = eng.net.transitions["work"]
    f.net.places["lamp"].add(Token())
    assert eng.needs(work)["when"] == [
        [{"term": "lamp", "met": True}, {"term": "$x.state=raw", "met": None}],
        [{"term": "!lamp", "met": False}],
    ]
    f.net.places["src"].add(Token(data={"state": "op1"}))
    assert eng.needs(work)["when"][0][1] == {"term": "$x.state=raw", "met": False}
    snap = eng.snapshot()
    assert snap["needs"]["work"]["take"] == [{"place": "src", "met": True}]
