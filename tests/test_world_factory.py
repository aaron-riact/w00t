"""The world factory: scenario `world:` block -> World + device registry."""
import pytest

from device import DeviceRegistry
from petri.__main__ import _build_world_phase_driver
from petri.scenarios import ScenarioLoadError, load_scenario, list_scenarios
from world import CNC, Part, World
from world.factory import (
    DEFAULT_WORLD_SPEC, WORLD_KINDS, build_driver, build_registry, build_world,
)

SCENARIO = """
name: test_world
places:
  source: {label: "raw stock", x: 0, y: 0}
transitions:
  t:
    x: 10
    y: 10
    phases: [{name: run, duration: 1}]
    consume: [{place: source, bind: x}]
    produce: [{place: source, ref: x}]
marking:
  source:
    - {label: P1}
world:
  machine:  {kind: cnc}
  arm:      {kind: robot}
  gripper1: {kind: gripper}
  gripper2: {kind: gripper}
"""


def test_load_parses_world_spec(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO)
    net = load_scenario(p)
    assert net.world_spec == {
        "machine": {"kind": "cnc"},
        "arm": {"kind": "robot"},
        "gripper1": {"kind": "gripper"},
        "gripper2": {"kind": "gripper"},
    }


def test_scenario_without_world_has_empty_spec():
    net = load_scenario(list_scenarios()["machine_tending"])
    assert net.world_spec == {}


def test_world_spec_serializes_in_to_dict(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO)
    net = load_scenario(p)
    assert net.to_dict()["world_spec"] == net.world_spec


def test_unknown_kind_is_load_error(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO.replace("gripper2: {kind: gripper}",
                                  "gripper2: {kind: lathe}"))
    with pytest.raises(ScenarioLoadError, match="unknown kind 'lathe'"):
        load_scenario(p)


def test_world_must_be_mapping(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO.replace("world:\n  machine:  {kind: cnc}\n  arm:      {kind: robot}\n  gripper1: {kind: gripper}\n  gripper2: {kind: gripper}\n",
                                  "world: not_a_mapping\n"))
    with pytest.raises(ScenarioLoadError, match="world must be a mapping"):
        load_scenario(p)


def test_build_world_makes_canonical_cell():
    w = build_world(DEFAULT_WORLD_SPEC, parts=[Part("p1"), Part("p2")])
    assert isinstance(w, World)
    assert [p.id for p in w.source] == ["p1", "p2"]
    assert w.station is not None
    assert w.cnc.bay2 is not None  # canonical two-bay CNC


def test_build_world_without_cnc_has_plain_cnc():
    spec = {"arm": {"kind": "robot"}}
    w = build_world(spec, parts=[])
    assert w.cnc.bay1 is None and w.cnc.bay2 is None


def test_build_registry_from_spec():
    reg = build_registry(DEFAULT_WORLD_SPEC, World(cnc=CNC()))
    assert sorted(d.id for d in reg.devices()) == ["arm", "gripper1", "gripper2", "machine"]
    assert reg.get("machine").supported_commands() == {"run", "door", "chuck"}
    assert reg.get("arm").supported_commands() == {"moveJ", "moveL"}
    assert reg.get("gripper1").supported_commands() == {"grasp"}


def test_build_registry_declared_id_must_match_adapter():
    spec = {"machine": {"kind": "cnc"}, "drill": {"kind": "robot"}}
    with pytest.raises(ValueError, match="must match the adapter"):
        build_registry(spec, World(cnc=CNC()))


def test_kind_vocabulary():
    assert WORLD_KINDS == {"cnc", "robot", "gripper"}


def test_build_driver_returns_world_phase_driver():
    from world.server_driver import WorldPhaseDriver
    driver = build_driver(DEFAULT_WORLD_SPEC, resolver_name="executor",
                          parts=[Part("p1")])
    assert isinstance(driver, WorldPhaseDriver)
    assert sorted(d.id for d in driver.registry.devices()) == ["arm", "gripper1", "gripper2", "machine"]


def test_build_driver_noop_resolver_without_executor():
    driver = build_driver(DEFAULT_WORLD_SPEC, resolver_name="foo",
                          parts=[Part("p1")])
    assert type(driver.resolver).__name__ == "NoopResolver"


def test_resolver_without_world_returns_none():
    assert _build_world_phase_driver("machine_tending", "executor", None) is None


def test_cli_uses_scenario_world_spec():
    from world.server_driver import WorldPhaseDriver
    driver = _build_world_phase_driver("torquestation_condensed", "executor",
                                       parts=2, machine_duration=0.3)
    assert isinstance(driver, WorldPhaseDriver)
    assert driver.world_spec["machine"]["kind"] == "cnc"
    assert [p.id for p in driver.world.source] == ["p1", "p2"]


def test_zero_duration_is_honoured_not_replaced_by_the_default():
    """`--arm-duration 0` means instant. `or MOTION_DURATION` treated 0 as
    unset and silently substituted the default."""
    from world import CNC, World
    from world.factory import DEFAULT_WORLD_SPEC, MOTION_DURATION, build_registry

    w = World(cnc=CNC())
    reg = build_registry(DEFAULT_WORLD_SPEC, w, arm_duration=0, gripper_duration=0)
    assert reg.get("arm")._duration == 0
    assert reg.get("gripper1")._duration == 0

    # Unset still defaults.
    reg = build_registry(DEFAULT_WORLD_SPEC, w)
    assert reg.get("arm")._duration == MOTION_DURATION
