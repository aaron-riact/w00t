"""End-to-end tests for the YAML scenario loader + the bundled scenarios."""
from __future__ import annotations

from pathlib import Path

import pytest

from petri import (
    FirstAvailable, PetriEngine, PetriNet, RandomChoice, ResourceToken, RoundRobin, Token,
    pack,
)
from petri.net import DeviceCommand, Phase
from petri.scenarios import (
    ScenarioLoadError, dump_scenario, list_scenarios, load_scenario,
)


SCENARIOS = list_scenarios()


def _drive_to_completion(eng: PetriEngine, sched, max_ticks: int = 2000) -> int:
    """Fire any enabled transition; tick once per loop until idle.

    With per-arc min_age guards, a place may transiently have no enabled
    transitions while its tokens age towards eligibility. We therefore
    require a short run of consecutive truly-idle iterations before
    declaring quiescence, so aging has a chance to re-enable progress.
    """
    quiet = 0
    for _ in range(max_ticks):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, consumed = choice
            eng.fire(t.id, [tok.id for tok in consumed])
            quiet = 0
        # These tests exercise net logic with a bare engine — no session, so
        # no DeviceMonitor. Stand in for it: a declared command phase has
        # nothing to dispatch to here, so complete it immediately. Without
        # this a converted net stalls, since command phases never tick down.
        for inst in list(eng.instances.values()):
            if (inst.state.value == "running"
                    and inst.phases[inst.phase_index].command is not None):
                eng.complete_command_phase(inst.id)
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            quiet += 1
            if quiet >= 8:
                return eng.clock
        else:
            quiet = 0
        eng.tick()
    raise RuntimeError("scenario did not finish in time")


def test_yaml_scenarios_are_discovered() -> None:
    assert "machine_tending" in SCENARIOS
    assert "wash_heavy" in SCENARIOS


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
def test_yaml_scenario_loads_and_validates(scenario_id: str) -> None:
    net = load_scenario(SCENARIOS[scenario_id])
    assert net.places and net.transitions
    # round-trip serialisation
    d = net.to_dict()
    assert d["name"] == scenario_id


def test_machine_tending_runs_to_completion() -> None:
    net = load_scenario(SCENARIOS["machine_tending"])
    initial = len(net.places["raw"].tokens)
    eng = PetriEngine(net)
    _drive_to_completion(eng, FirstAvailable())
    assert len(net.places["output"].tokens) == initial
    # All resources back in their free pools.
    assert len(net.places["robot_free"].tokens) == 1
    assert len(net.places["cnc_free"].tokens) == 2
    assert len(net.places["washer_free"].tokens) == 1
    # CNC lanes are drained — both A and B done places empty.
    assert len(net.places["cnc_done_A"].tokens) == 0
    assert len(net.places["cnc_done_B"].tokens) == 0


def test_machine_tending_uses_two_cncs_in_parallel() -> None:
    """Both CNCs should be holding parts simultaneously — that's the parallelism
    payoff. The robot serialises pick/load/unload, so machining itself often
    runs sequentially; what matters is both CNC slots are in use at once."""
    net = load_scenario(SCENARIOS["machine_tending"])
    eng = PetriEngine(net)
    sched = RoundRobin()
    seen_two_busy = False
    for _ in range(2000):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, consumed = choice
            eng.fire(t.id, [tok.id for tok in consumed])
        cnc_in_use = (
            len(net.places["in_cnc_A"].tokens)
            + len(net.places["in_cnc_B"].tokens)
            + len(net.places["cnc_done_A"].tokens)
            + len(net.places["cnc_done_B"].tokens)
            + sum(1 for i in eng.instances.values()
                  if i.state.value == "running"
                  and i.transition_id in ("machine_A", "machine_B"))
        )
        if cnc_in_use >= 2:
            seen_two_busy = True
            break
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            break
        eng.tick()
    assert seen_two_busy, "expected both CNC slots to be in use simultaneously"


def test_wash_heavy_runs_to_completion() -> None:
    net = load_scenario(SCENARIOS["wash_heavy"])
    initial = len(net.places["raw"].tokens)
    eng = PetriEngine(net)
    _drive_to_completion(eng, FirstAvailable())
    assert len(net.places["output"].tokens) == initial
    assert len(net.places["washer_free"].tokens) == 3
    assert len(net.places["cnc_free"].tokens) == 1


def test_wash_heavy_uses_multiple_washers_in_parallel() -> None:
    """The bottleneck inverts — multiple washer slots should be in use."""
    net = load_scenario(SCENARIOS["wash_heavy"])
    eng = PetriEngine(net)
    sched = RoundRobin()
    seen_two_washers = False
    for _ in range(2000):
        choice = sched.choose(eng.enabled_transitions())
        if choice is not None:
            t, consumed = choice
            eng.fire(t.id, [tok.id for tok in consumed])
        washers_in_use = (
            len(net.places["in_washer"].tokens)
            + len(net.places["washed"].tokens)
            + sum(1 for i in eng.instances.values()
                  if i.state.value == "running" and i.transition_id == "wash")
        )
        if washers_in_use >= 2:
            seen_two_washers = True
            break
        running = any(i.state.value == "running" for i in eng.instances.values())
        if choice is None and not running:
            break
        eng.tick()
    assert seen_two_washers, "expected at least two washer slots in use"


def test_marking_creates_correct_token_kinds() -> None:
    net = load_scenario(SCENARIOS["machine_tending"])
    raw_tokens = net.places["raw"].tokens
    assert all(t.kind == "part" for t in raw_tokens)
    assert all(t.data["label"].startswith("P") for t in raw_tokens)
    free = net.places["robot_free"].tokens
    assert all(isinstance(t, ResourceToken) for t in free)
    assert {t.resource_id for t in free} == {"R1"}


def test_robot_paths_through_washer() -> None:
    """The robot goes through wash_unload → holding_washed → place_out for
    washed parts. At the end it must be returned to robot_free."""
    net = load_scenario(SCENARIOS["machine_tending"])
    eng = PetriEngine(net)
    _drive_to_completion(eng, FirstAvailable())

    assert len(net.places["output"].tokens) == 5
    assert len(net.places["robot_free"].tokens) == 1
    assert len(net.places["washer_free"].tokens) == 1


def test_dump_scenario_round_trips_positions(tmp_path: Path) -> None:
    src = SCENARIOS["machine_tending"]
    net = load_scenario(src)

    from dataclasses import replace
    orig_x = net.transitions["pick"].layout.x
    net.transitions["pick"].layout = replace(net.transitions["pick"].layout, x=999)

    dst = tmp_path / "test.yaml"
    dst.write_text(src.read_text())
    dump_scenario(net, dst)

    reloaded = load_scenario(dst)
    assert reloaded.transitions["pick"].layout.x == 999
    assert reloaded.transitions["pick"].layout.y == net.transitions["pick"].layout.y
    for pid, p in net.places.items():
        rp = reloaded.places[pid]
        assert rp.layout.x == p.layout.x
        assert rp.layout.y == p.layout.y
    for tid, t in net.transitions.items():
        rt = reloaded.transitions[tid]
        assert rt.layout.x == t.layout.x
        assert rt.layout.y == t.layout.y


def test_dump_scenario_preserves_non_position_fields(tmp_path: Path) -> None:
    src = SCENARIOS["machine_tending"]
    net = load_scenario(src)
    dst = tmp_path / "test.yaml"
    dst.write_text(src.read_text())
    dump_scenario(net, dst)
    reloaded = load_scenario(dst)

    assert reloaded.name == net.name
    assert reloaded.description == net.description
    assert set(reloaded.places) == set(net.places)
    assert set(reloaded.transitions) == set(net.transitions)
    for tid, t in net.transitions.items():
        rt = reloaded.transitions[tid]
        assert len(rt.consume) == len(t.consume)
        assert len(rt.produce) == len(t.produce)
        assert len(rt.static_phases) == len(t.static_phases)


def test_marking_composite_token(tmp_path: Path) -> None:
    src = SCENARIOS["machine_tending"]
    raw = src.read_text()
    composite_marking = """
  tsEmpty:
    - parts:
        vice: {resource: vice, id: V1}
        part: {label: P0}
"""
    # Append composite marking to a copy — place tsEmpty doesn't exist in
    # machine_tending, so we add it.
    import yaml
    data = yaml.safe_load(raw)
    data.setdefault("places", {})["tsEmpty"] = {"label": "test", "x": 0, "y": 0}
    data["marking"]["tsEmpty"] = yaml.safe_load(composite_marking)["tsEmpty"]

    dst = tmp_path / "composite.yaml"
    with open(dst, "w") as f:
        yaml.dump(data, f, sort_keys=False)

    net = load_scenario(dst)
    toks = list(net.places["tsEmpty"].tokens)
    assert len(toks) == 1
    t = toks[0]
    assert t.is_composite
    assert set(t.parts) == {"vice", "part"}
    assert t.parts["vice"].resource_type == "vice"
    assert t.parts["vice"].resource_id == "V1"
    assert t.parts["part"].data["label"] == "P0"


def test_pack_fallback_loads_from_yaml(tmp_path: Path) -> None:
    yaml_text = """
name: pack_fallback
places:
  machine: {capacity: 1}
transitions:
  process:
    consume:
      - {place: machine, bind: v,
         unpack: {vise: vise, "?part": part, "?semipart": semipart, "?donepart": donepart}}
    produce:
      - {place: machine, pack: {vise: vise, semipart: part, donepart: [semipart, donepart]}}
marking:
  machine:
    - parts: {vise: {resource: vise, id: V1}}
"""
    dst = tmp_path / "pack_fallback.yaml"
    dst.write_text(yaml_text)
    net = load_scenario(dst)
    expr = net.transitions["process"].produce[0].expr
    assert expr.roles["donepart"] == ("semipart", "donepart")

    eng = PetriEngine(net)
    inst = eng.fire("process")
    eng.tick()
    assert inst.state.value == "done"
    tok = net.places["machine"].tokens[0]
    assert set(tok.parts) == {"vise"}


def test_state_transition_loads_from_yaml(tmp_path: Path) -> None:
    yaml_text = """
name: state_transition
places:
  machine: {capacity: 1}
transitions:
  process:
    consume:
      - {place: machine, bind: v, unpack: {vise: vise, "?part": part}}
    produce:
      - {place: machine,
         pack: {vise: vise, part: {ref: part, state: {raw: semi, semi: done, done: done}}}}
marking:
  machine:
    - parts:
        vise: {resource: vise, id: V1}
        part: {label: P1, state: raw}
"""
    dst = tmp_path / "state_transition.yaml"
    dst.write_text(yaml_text)
    from petri import Pack, StateTransition
    net = load_scenario(dst)
    expr = net.transitions["process"].produce[0].expr
    assert isinstance(expr, Pack)
    role = expr.roles["part"]
    assert isinstance(role, StateTransition)
    assert role.table == {"raw": "semi", "semi": "done", "done": "done"}

    eng = PetriEngine(net)
    inst = eng.fire("process")
    eng.tick()
    assert inst.state.value == "done"
    tok = net.places["machine"].tokens[0]
    assert tok.parts["part"].data["state"] == "semi"  # raw advanced to semi

    d = net.to_dict()
    assert d["transitions"][0]["produce"][0]["expr"]["pack"]["part"] == {
        "ref": "part", "state": {"raw": "semi", "semi": "done", "done": "done"}}


def test_macro_transitions_load_from_yaml(tmp_path: Path) -> None:
    yaml_text = """
name: macro_test
places:
  a: {x: 0, y: 0}
  b: {x: 100, y: 0}
  res: {x: 50, y: 100, resource_pool: robot}
transitions:
  t1:
    x: 50
    y: 0
    phases: [{name: go, duration: 1}]
    consume:
      - {place: a, bind: x}
      - {place: res, bind: r}
    produce:
      - {place: b, ref: x}
      - {place: res, ref: r, is_return: true}
  t2:
    x: 50
    y: 50
    phases: [{name: go, duration: 1}]
    consume:
      - {place: b, bind: x}
      - {place: res, bind: r}
    produce:
      - {place: a, ref: x}
      - {place: res, ref: r, is_return: true}
macro_transitions:
  ab:
    label: "A ↔ B"
    x: 50
    y: 20
    children: [t1, t2]
marking:
  a:
    - {label: P1}
  res:
    - {resource: robot, id: R1}
"""
    path = tmp_path / "macro_test.yaml"
    path.write_text(yaml_text)
    net = load_scenario(path)

    assert "ab" in net.macro_transitions
    m = net.macro_transitions["ab"]
    assert m.label == "A ↔ B"
    assert m.children == ["t1", "t2"]
    assert m.layout.x == 50
    assert m.layout.y == 20

    # Arcs skip children, emit macro-level arcs
    arcs = net.arcs()
    assert not any(a["src"] == "t1" or a["dst"] == "t1" for a in arcs)
    assert not any(a["src"] == "t2" or a["dst"] == "t2" for a in arcs)

    macro_ins = [a for a in arcs if a["dst"] == "ab" and a["kind"] == "in"]
    macro_outs = [a for a in arcs if a["src"] == "ab" and a["kind"] == "out"]
    assert {a["src"] for a in macro_ins} == {"a", "b", "res"}
    assert {a["dst"] for a in macro_outs} == {"a", "b", "res"}


def test_macro_transitions_invalid_child_raises(tmp_path: Path) -> None:
    yaml_text = """
name: bad_macro
places:
  a: {x: 0, y: 0}
transitions:
  t1:
    x: 50
    y: 0
    phases: [{name: go}]
    consume: [{place: a, bind: x}]
    produce: [{place: a, ref: x}]
macro_transitions:
  m:
    children: [t1, nonexistent]
marking: {}
"""
    path = tmp_path / "bad_macro.yaml"
    path.write_text(yaml_text)
    from petri.scenarios import ScenarioLoadError
    with pytest.raises(ScenarioLoadError, match="nonexistent"):
        load_scenario(path)


def test_goals_block_loads_from_yaml(tmp_path: Path) -> None:
    yaml_text = """
name: goals_test
places:
  src: {x: 0, y: 0}
  dst: {x: 100, y: 0}
transitions:
  move:
    x: 50
    y: 0
    phases: [{name: go, duration: 1}]
    condition: "@goal VALUE"
    consume:
      - {place: src, bind: x}
    produce:
      - {place: dst, ref: x}
goals:
  - when: src
    goal: VALUE
marking:
  src:
    - {label: P1}
"""
    path = tmp_path / "goals_test.yaml"
    path.write_text(yaml_text)
    net = load_scenario(path)

    assert len(net.goals) == 1
    assert net.goals[0].when == "src"
    assert net.goals[0].goal == "VALUE"

    eng = PetriEngine(net)
    assert eng.goal == "VALUE"
    assert [t.id for t, _ in eng.enabled_transitions()] == ["move"]
    eng.fire("move"); eng.tick()
    assert eng.goal is None


# --------------------------------------------------------------------------- #
# torquestation_goals — invariant harness                                     #
# --------------------------------------------------------------------------- #

def _make_pose(pose: str) -> PetriNet:
    net = load_scenario(SCENARIOS["torquestation_goals"])
    for p in net.places.values():
        p.tokens.clear()

    def vise(vid: str) -> Token:
        return pack({"vise": ResourceToken(resource_type="vise", resource_id=vid)})

    def part(label: str) -> Token:
        return Token(kind="part", data={"label": label, "state": "raw"})

    placements = {
        "normal":          {"station": [vise("V1")], "machine_v2": [vise("V2")]},
        "both_in_cncs":    {"machine_v1": [vise("V1")], "machine_v2": [vise("V2")]},
        "v2_station":      {"machine_v1": [vise("V1")], "station": [vise("V2")]},
    }
    for pid, toks in placements[pose].items():
        for tok in toks:
            net.places[pid].add(tok)
    for i in range(1, 5):
        net.places["source"].add(part(f"P{i}"))
    net.places["robot_free"].add(ResourceToken(resource_type="robot", resource_id="R1"))
    net.places["gripper_free"].add(ResourceToken(
        resource_type="gripper", resource_id="G1", data={"device": "gripper1"}))
    net.places["gripper_free"].add(ResourceToken(
        resource_type="gripper", resource_id="G2", data={"device": "gripper2"}))
    return net


GOAL_SCHEDULERS = [
    pytest.param(FirstAvailable(), id="first_available"),
    pytest.param(RandomChoice(0), id="random_choice_seed0"),
    pytest.param(RandomChoice(1), id="random_choice_seed1"),
    pytest.param(RandomChoice(7), id="random_choice_seed7"),
]


@pytest.mark.parametrize("sched", GOAL_SCHEDULERS)
@pytest.mark.parametrize("pose", ["normal", "both_in_cncs", "v2_station"])
def test_goals_net_completes_without_deadlock(sched, pose: str) -> None:
    net = _make_pose(pose)
    eng = PetriEngine(net)
    _drive_to_completion(eng, sched)
    # Every raw part that left source reaches the output bin.
    assert len(net.places["output"].tokens) == 4
    assert len(net.places["source"].tokens) == 0
    # Only done parts may reach the output — place_done is per-token.
    assert all(t.data.get("state") == "done"
               for t in net.places["output"].tokens)
    # Completion is real quiescence, not a 2000-tick stall.
    assert eng.clock < 2000


def test_goals_net_against_the_world_output_only_done() -> None:
    """Driven against the world model, the goals net completes and only done
    parts reach the output (no semi placement, no desync/hang).

    Runs through the real Session and pump via the headless harness, so this
    exercises the same path `python -m petri --world` does — there is no
    second engine loop for it to drift from.
    """
    import asyncio
    import io

    from petri import headless
    from petri.runtime import Session, SessionConfig
    from world import CNC, Part, Vise, World
    from world.server_driver import WorldPhaseDriver

    net = load_scenario(SCENARIOS["torquestation_goals"])
    w = World(
        # chuck clamped, as world.factory builds it — machine.run refuses a
        # released chuck, where the raw Process() primitive never checked.
        cnc=CNC(bay1=None, bay2=Vise("vB"), chuck=True),
        station=Vise("vA"),
        source=[Part(f"p{i+1}") for i in range(4)],
    )
    session = Session(
        SessionConfig(scenarios=dict(SCENARIOS),
                      initial_scenario="torquestation_goals"),
        phase_driver=WorldPhaseDriver(
            w, world_spec=net.world_spec,
            machine_duration=0, arm_duration=0, gripper_duration=0,
        ),
    )
    asyncio.run(headless.run(session, max_steps=2000, out=io.StringIO()))
    assert session.pump_error is None
    assert session.engine.clock < 2000, "did not finish in time"

    places = session.engine.net.places
    assert len(places["output"].tokens) == 4
    assert all(t.data.get("state") == "done" for t in places["output"].tokens)
    # The world agrees with the marking — that is the point of running it.
    assert len(w.output) == 4
    assert all(p.state.name == "DONE" for p in w.output)


def test_arm_moves_name_their_tcp() -> None:
    """Every declared arm move names the tool it moves.

    A move with no TCP is under-specified — the arm always carries one, and
    which one it is changes what the motion means: only the fork's approach
    transfers a vise. The omission is invisible in the marking, so it is
    asserted over the shipped nets rather than left to review. (Found by the
    device panel's TCP chip: the arm sat on `fork` right through a gripper
    pick, because pick_part actuated a gripper without moving the arm first.)
    """
    missing = []
    for scenario_id, path in sorted(SCENARIOS.items()):
        net = load_scenario(path)
        for transition in net.transitions.values():
            for index, phase in enumerate(transition.static_phases):
                cmd = phase.command
                if cmd and cmd.device_id == "arm" and "tcp" not in cmd.args:
                    missing.append(
                        f"{scenario_id}/{transition.id} phase {index}: "
                        f"{cmd.name} {dict(cmd.args)}"
                    )
    assert not missing, "arm moves with no tcp:\n  " + "\n  ".join(missing)


def test_a_gripper_is_only_actuated_where_the_arm_was_sent() -> None:
    """A grasp or release must be preceded by an arm move in the same
    transition.

    Actuating a gripper wherever the arm happens to be standing is the same
    defect from the other side: it reads as correct in the marking while the
    world has the arm somewhere else entirely. Neither command names a place
    — where the part comes from or goes to follows from where the arm was
    sent — so the move is the only thing that makes them well defined.
    """
    stranded = []
    for scenario_id, path in sorted(SCENARIOS.items()):
        net = load_scenario(path)
        for transition in net.transitions.values():
            moved = False
            for index, phase in enumerate(transition.static_phases):
                cmd = phase.command
                if cmd is None:
                    continue
                if cmd.device_id == "arm":
                    moved = True
                elif cmd.name in ("grasp", "release") and not moved:
                    stranded.append(
                        f"{scenario_id}/{transition.id} phase {index}: {cmd.name}")
    assert not stranded, ("gripper actuated with no preceding arm move:\n  "
                          + "\n  ".join(stranded))


def test_phase_declares_a_device_command(tmp_path: Path) -> None:
    """A phase can name the command it dispatches, instead of a bare label
    that some Python side-table has to map back to a device."""
    src = tmp_path / "cmd.yaml"
    src.write_text(
        "name: cmd\n"
        "devices:\n"
        "  arm: [moveL]\n"
        "places:\n"
        "  a: {x: 0, y: 0}\n"
        "  b: {x: 1, y: 0}\n"
        "transitions:\n"
        "  move:\n"
        "    phases:\n"
        "      - {command: {device: arm, name: moveL, args: {target: station}}}\n"
        "      - {name: settle, duration: 2}\n"
        "    consume: [{place: a, bind: x}]\n"
        "    produce: [{place: b, ref: x}]\n"
    )
    net = load_scenario(src)
    first, second = net.transitions["move"].static_phases

    assert first.command == DeviceCommand("arm", "moveL", {"target": "station"})
    assert first.name == "arm.moveL"      # names itself after what it dispatches
    assert second.command is None          # a plain phase is still a timed wait
    assert second.duration == 2


def test_phase_command_requires_device_and_name(tmp_path: Path) -> None:
    src = tmp_path / "bad.yaml"
    src.write_text(
        "name: bad\n"
        "places:\n"
        "  a: {x: 0, y: 0}\n"
        "transitions:\n"
        "  move:\n"
        "    phases: [{command: {device: arm}}]\n"
        "    consume: [{place: a, bind: x}]\n"
        "    produce: []\n"
    )
    with pytest.raises(ScenarioLoadError, match="needs both 'device' and 'name'"):
        load_scenario(src)


# --------------------------------------------------------------------------- #
# Load-time device validation                                                 #
# --------------------------------------------------------------------------- #

def _cmd_scenario(tmp_path: Path, *, devices: str, phase: str,
                  lease: str = "{resource: gripper, id: G1, device: gripper1}") -> Path:
    src = tmp_path / "s.yaml"
    src.write_text(
        "name: s\n"
        f"devices:\n{devices}"
        "places:\n"
        "  a: {x: 0, y: 0}\n"
        "  b: {x: 1, y: 0}\n"
        "  gripper_free: {x: 2, y: 0, resource_pool: gripper}\n"
        "transitions:\n"
        "  grab:\n"
        f"    phases: [{phase}]\n"
        "    consume: [{place: a, bind: x}, {place: gripper_free, bind: gripper}]\n"
        "    produce: [{place: b, ref: x}]\n"
        "marking:\n"
        "  gripper_free:\n"
        f"    - {lease}\n"
    )
    return src


def test_load_accepts_a_declared_leased_device(tmp_path: Path) -> None:
    net = load_scenario(_cmd_scenario(
        tmp_path,
        devices="  gripper1: [grasp]\n",
        phase="{command: {device: $gripper, name: grasp}}",
    ))
    assert net.transitions["grab"].static_phases[0].command.device_id == "$gripper"


def test_load_rejects_a_lease_naming_an_undeclared_device(tmp_path: Path) -> None:
    """The typo case: `device: gripperX` on the token, nothing by that name
    in `devices:`. Caught at load, not on the tick that fires it."""
    with pytest.raises(ScenarioLoadError, match="undeclared device 'gripperX'"):
        load_scenario(_cmd_scenario(
            tmp_path,
            devices="  gripper1: [grasp]\n",
            phase="{command: {device: $gripper, name: grasp}}",
            lease="{resource: gripper, id: G1, device: gripperX}",
        ))


def test_load_rejects_a_lease_with_no_device_at_all(tmp_path: Path) -> None:
    with pytest.raises(ScenarioLoadError, match="declares no 'device'"):
        load_scenario(_cmd_scenario(
            tmp_path,
            devices="  gripper1: [grasp]\n",
            phase="{command: {device: $gripper, name: grasp}}",
            lease="{resource: gripper, id: G1}",
        ))


def test_load_rejects_a_var_the_transition_does_not_bind(tmp_path: Path) -> None:
    with pytest.raises(ScenarioLoadError, match="binds no variable 'tool'"):
        load_scenario(_cmd_scenario(
            tmp_path,
            devices="  gripper1: [grasp]\n",
            phase="{command: {device: $tool, name: grasp}}",
        ))


def test_load_rejects_a_command_the_device_does_not_declare(tmp_path: Path) -> None:
    with pytest.raises(ScenarioLoadError, match="does not declare command 'weld'"):
        load_scenario(_cmd_scenario(
            tmp_path,
            devices="  gripper1: [grasp]\n",
            phase="{command: {device: $gripper, name: weld}}",
        ))


def test_load_rejects_a_literal_device_that_is_not_declared(tmp_path: Path) -> None:
    with pytest.raises(ScenarioLoadError, match="undeclared device 'arm'"):
        load_scenario(_cmd_scenario(
            tmp_path,
            devices="  gripper1: [grasp]\n",
            phase="{command: {device: arm, name: moveL}}",
        ))


def test_override_source_parts_keeps_merge_views_in_sync() -> None:
    """The override goes through Place.add/remove — the sole maintainers of
    merge views — so a merge over `source` sees the new stock, not the
    tokens the YAML shipped with."""
    from petri import Flow, MergeNode, consume, emit
    from petri.scenarios import override_source_parts

    f = Flow()
    f.place("source"); f.place("other"); f.place("dst")
    f.net.add_merge(MergeNode("m", inputs=("source", "other")))
    f.transition("take", consume=[consume("m", "x")], produce=[emit("dst", "x")])
    net = f.build()
    net.places["source"].add(Token(data={"label": "OLD"}))

    override_source_parts(net, 3)

    assert [t.data["label"] for t in net.places["source"].tokens] == ["P1", "P2", "P3"]
    assert sorted(t.data["label"] for t in net.merges["m"].tokens) == ["P1", "P2", "P3"]


def test_override_source_parts_copies_the_declared_raw_part() -> None:
    """Scaled stock was built as kind 'token' while the YAML declares kind
    'part' — the same raw part, two shapes, so anything comparing tokens by
    shape (the safe-state filter) saw scaled stock as a different thing."""
    from petri.scenarios import list_scenarios, load_scenario, override_source_parts

    net = load_scenario(list_scenarios()["torquestation_goals"])
    declared = net.places["source"].tokens[0]
    override_source_parts(net, 5)
    toks = net.places["source"].tokens
    assert [t.data["label"] for t in toks] == ["P1", "P2", "P3", "P4", "P5"]
    assert {t.kind for t in toks} == {declared.kind}
    assert all({**t.data, "label": None} == {**declared.data, "label": None} for t in toks)
    assert len({t.id for t in toks}) == 5


# --------------------------------------------------------------------------- #
# flip_cell: one arm, one CNC with door and chuck, a part machined twice      #
# --------------------------------------------------------------------------- #

def _flip_cell_engine():
    from petri.engine import PetriEngine
    from petri.scenarios import list_scenarios, load_scenario

    net = load_scenario(list_scenarios()["flip_cell"])
    return net, PetriEngine(net)


def _run_to_rest(engine, tid):
    engine.fire(tid)
    while engine.instances:
        engine.tick()


def test_flip_cell_machines_a_part_twice_with_a_regrasp_between() -> None:
    """op1 on face A; put down in the nest and picked up from the other
    side, which turns it over; op2 on face B."""
    net, engine = _flip_cell_engine()
    assert net.part_states() == ["raw", "op1", "done"]
    in_chuck = ["enter", "chuck.insert", "clamp", "chuck.release", "leave", "close_door"]
    out_of_chuck = ["open_door", "enter", "chuck.grip", "unclamp", "chuck.withdraw", "leave"]
    regrasp = ["put_nest", "pick_nest"]
    for tid in (["pick", "open_door", *in_chuck, "op1", *out_of_chuck, *regrasp, *in_chuck,
                 "op2", *out_of_chuck, "put"]):
        _run_to_rest(engine, tid)
    assert [(t.data["state"], t.data["face"]) for t in net.places["output"].tokens] == [("done", "B")]
    assert [t.kind for t in net.places["catcher"].tokens] == ["offcut"]   # op1's offcut


def test_flip_cell_door_does_not_close_on_the_arm() -> None:
    net, engine = _flip_cell_engine()
    enabled = lambda: {t.id for t, _ in engine.enabled_transitions()}
    _run_to_rest(engine, "open_door")
    _run_to_rest(engine, "enter")
    assert "close_door" not in enabled()
    _run_to_rest(engine, "leave")
    assert "close_door" in enabled()


def test_flip_cell_interlocks_are_the_machines() -> None:
    """The arm passes only an open door; the controller starts a cycle only
    with the door shut and the chuck clamped. A part may still be released
    into the open chuck, loose — that is a choice, and a workflow's rule."""
    net, engine = _flip_cell_engine()
    enabled = lambda: {t.id for t, _ in engine.enabled_transitions()}
    assert "enter" not in enabled()                     # the door is shut
    for tid in ["pick", "open_door", "enter", "chuck.insert", "chuck.release", "leave"]:
        _run_to_rest(engine, tid)
    assert net.places["in_chuck"].tokens and net.places["chuck_open"].tokens   # loose
    assert "op1" not in enabled()
    for tid in ["clamp", "close_door"]:
        _run_to_rest(engine, tid)
    assert "op1" in enabled()


def test_flip_cell_controller_does_one_thing_at_a_time() -> None:
    """One CNC controller drives door, chuck and spindle: while it cuts,
    neither the door nor the chuck can move."""
    net, engine = _flip_cell_engine()
    enabled = lambda: {t.id for t, _ in engine.enabled_transitions()}
    for tid in ["pick", "open_door", "enter", "chuck.insert", "clamp", "chuck.release", "leave",
                "close_door"]:
        _run_to_rest(engine, tid)
    engine.fire("op1")                                  # cutting now
    assert not {"open_door", "unclamp"} & enabled()


# --------------------------------------------------------------------------- #
# Shorthands                                                                  #
# --------------------------------------------------------------------------- #

def _load_text(tmp_path, text):
    path = tmp_path / "cell.yaml"
    path.write_text(text)
    return load_scenario(path)


def test_ticks_is_one_phase_named_after_the_move(tmp_path) -> None:
    net = _load_text(tmp_path, "places: {a: {}, b: {}}\n"
                               "transitions:\n  pick:\n    ticks: 4\n"
                               "    consume: [{place: a, bind: x}]\n"
                               "    produce: [{place: b, ref: x}]\n")
    assert net.transitions["pick"].static_phases == (Phase("pick", 4),)


def test_ticks_and_phases_together_are_refused(tmp_path) -> None:
    with pytest.raises(ScenarioLoadError, match="give ticks or phases, not both"):
        _load_text(tmp_path, "places: {a: {}}\ntransitions:\n"
                             "  t: {ticks: 2, phases: [{name: p, duration: 2}]}\n")


def test_occupies_holds_a_token_while_the_move_runs(tmp_path) -> None:
    """`occupies: [arm]` is a consume of the arm and its return: gone while
    the move runs, back when it lands, drawn as a return arc."""
    net = _load_text(tmp_path, "places: {a: {}, b: {}, arm: {resource_pool: robot}}\n"
                               "transitions:\n  move:\n    ticks: 2\n    occupies: [arm]\n"
                               "    consume: [{place: a, bind: x}]\n"
                               "    produce: [{place: b, ref: x}]\n"
                               "marking: {a: [{label: P1}], arm: [{resource: robot, id: R1}]}\n")
    assert {(a["src"], a["dst"], a["is_return"]) for a in net.arcs() if "arm" in (a["src"], a["dst"])} == {
        ("arm", "move", False), ("move", "arm", True)}
    engine = PetriEngine(net)
    engine.fire("move")
    assert not net.places["arm"].tokens
    engine.tick(); engine.tick()
    assert [t.resource_id for t in net.places["arm"].tokens] == ["R1"]
    assert net.places["b"].tokens


def test_a_template_occupies_the_parents_place(tmp_path) -> None:
    (tmp_path / "subnets").mkdir()
    (tmp_path / "subnets" / "step.yaml").write_text(
        "ports: [src, dst, arm]\n"
        "transitions:\n  go: {occupies: [arm], consume: [{place: src, bind: x}],"
        " produce: [{place: dst, ref: x}]}\n")
    net = _load_text(tmp_path, "places: {a: {}, b: {}, robot: {}}\n"
                               "use:\n  s: {subnet: step, ports: {src: a, dst: b, arm: robot}}\n")
    assert "robot" in {arc.place for arc in net.transitions["s.go"].consume}


def test_an_unlabelled_node_is_its_id_read_aloud(tmp_path) -> None:
    net = _load_text(tmp_path, "places: {in_chuck: {}, arm_out: {label: arm outside}}\n"
                               "transitions:\n  open_door: {}\n")
    assert net.places["in_chuck"].label == "in chuck"
    assert net.places["arm_out"].label == "arm outside"
    assert net.transitions["open_door"].label == "open door"


def test_a_bare_id_in_a_pool_is_a_resource_of_its_type(tmp_path) -> None:
    net = _load_text(tmp_path, "places: {gripper_free: {resource_pool: gripper}}\n"
                               "marking: {gripper_free: [G1, G2]}\n")
    assert [(t.resource_type, t.resource_id) for t in net.places["gripper_free"].tokens] == [
        ("gripper", "G1"), ("gripper", "G2")]
    with pytest.raises(ScenarioLoadError, match="is no resource_pool"):
        _load_text(tmp_path, "places: {tray: {}}\nmarking: {tray: [P1]}\n")


# --------------------------------------------------------------------------- #
# A shipped layout draws no node over another                                 #
# --------------------------------------------------------------------------- #

def _drawn_boxes(net):
    """Each node's drawn box as the UI draws it (app.js: PLACE_R 28, a
    transition 96×44, a macro 150×80), and a place's label below it at
    about 6 px a letter. A macro's children are drawn inside it."""
    inside = {c for m in net.get("macro_transitions", []) for c in m["children"]}
    for p in net["places"] + net.get("merges", []):
        x, y = p["layout"]["x"], p["layout"]["y"]
        half = max(28, 3 * len(p["label"]))
        yield p["id"], (x - 28, y - 28, x + 28, y + 28)
        yield f"{p['id']} label", (x - half, y + 30, x + half, y + 46)
    for t in net["transitions"]:
        if t["id"] not in inside:
            x, y = t["layout"]["x"], t["layout"]["y"]
            yield t["id"], (x - 48, y - 22, x + 48, y + 22)
    for m in net.get("macro_transitions", []):
        x, y = m["layout"]["x"], m["layout"]["y"]
        yield m["id"], (x - 75, y - 40, x + 75, y + 40)


@pytest.mark.parametrize("scenario", sorted(list_scenarios()))
def test_no_node_is_drawn_over_another(scenario):
    boxes = list(_drawn_boxes(load_scenario(list_scenarios()[scenario]).to_dict()))
    overlaps = [(a, b) for i, (a, (ax0, ay0, ax1, ay1)) in enumerate(boxes)
                for b, (bx0, by0, bx1, by1) in boxes[i + 1:]
                if ax0 < bx1 and bx0 < ax1 and ay0 < by1 and by0 < ay1]
    assert overlaps == []
