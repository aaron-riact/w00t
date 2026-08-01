"""Net-declared device requirements: YAML -> PetriNet.devices -> provision."""
import json
from pathlib import Path

import pytest

from device import ArmDevice, CapabilityError, DeviceRegistry, provision
from device.mock import MockDevice
from device.world import MachineDevice
from petri.scenarios import ScenarioLoadError, load_scenario
from world import CNC, World

SCENARIO = """
name: test_devices
places:
  p:
    x: 0
    y: 0
transitions:
  t:
    x: 10
    y: 10
    phases: [{name: run, duration: 1}]
    consume: [{place: p, bind: x}]
    produce: [{place: p, ref: x}]
marking:
  p:
    - {label: P1}
devices:
  machine: [run, door]
  arm: [moveJ]
"""


def test_load_parses_devices(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO)
    net = load_scenario(p)
    assert net.devices == {"machine": {"run", "door"}, "arm": {"moveJ"}}


def test_devices_serialize_in_to_dict(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO)
    net = load_scenario(p)
    d = json.loads(json.dumps(net.to_dict()))
    assert d["devices"] == {"machine": ["door", "run"], "arm": ["moveJ"]}


def test_provision_against_loaded_net(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO)
    net = load_scenario(p)

    reg = DeviceRegistry()
    reg.register(MachineDevice(World(cnc=CNC())))
    reg.register(ArmDevice(World(cnc=CNC())))
    provision(reg, net.devices)
    assert reg.is_bound("machine")
    assert reg.is_bound("arm")


def test_provision_fails_loudly_on_missing_capability(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO)
    net = load_scenario(p)

    reg = DeviceRegistry()
    reg.register(MockDevice("machine", {"run"}))  # missing door
    reg.register(ArmDevice(World(cnc=CNC())))
    with pytest.raises(CapabilityError):
        provision(reg, net.devices)


def test_devices_must_be_mapping(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(SCENARIO.replace("devices:\n  machine: [run, door]\n  arm: [moveJ]\n",
                                  "devices: not_a_mapping\n"))
    with pytest.raises(ScenarioLoadError):
        load_scenario(p)