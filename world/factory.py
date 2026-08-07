"""Build a World and its device registry from a scenario's `world:` block.

The block is a world-model declaration that also carries the drivers: a
mapping of driver id -> {kind: ...}. `kind` selects the simulated adapter.
For now the declaration is drivers-only — the passive scene (station, source,
output, vises) stays implied until the world model completes.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from device.base import DeviceRegistry
from device.world import ArmDevice, GripperDevice, MachineDevice
from world import CNC, Part, Vise, World

# Known world device kinds: kind -> simulated adapter.
WORLD_KINDS = frozenset({"cnc", "robot", "gripper"})

# Seconds per arm move / gripper grasp, so resolved command phases read as
# visible steps in the UI. The machine's pacing is the machine_duration knob
# instead — machining is the long pole of the cell.
MOTION_DURATION = 0.3

# Driver manifest used when a WorldPhaseDriver is built without an explicit
# `world:` declaration (the canonical simulated cell).
DEFAULT_WORLD_SPEC: Dict[str, Dict[str, Any]] = {
    "machine": {"kind": "cnc"},
    "arm": {"kind": "robot"},
    "gripper1": {"kind": "gripper"},
    "gripper2": {"kind": "gripper"},
}


def build_world(world_spec: Mapping[str, Mapping[str, Any]], *, parts: List[Part]) -> World:
    """Construct a World from the declared drivers and raw stock.

    A `cnc` driver gets the canonical two-bay CNC (chuck clamped, so the
    scenario can machine without door/chuck gymnastics). The station is a
    vise; source is the raw parts; the arm is the default. The passive scene
    is implied until the declaration grows to cover it.
    """
    kinds = {spec["kind"] for spec in world_spec.values()}
    cnc = CNC(bay1=None, bay2=Vise("vB"), chuck=True) if "cnc" in kinds else CNC()
    return World(cnc=cnc, station=Vise("vA"), source=list(parts))


def build_registry(
    world_spec: Mapping[str, Mapping[str, Any]],
    world: World,
    *,
    machine_duration: Optional[float] = None,
    arm_duration: Optional[float] = None,
    gripper_duration: Optional[float] = None,
) -> DeviceRegistry:
    """Build the driver registry for a `world:` declaration.

    Each declared driver becomes its simulated adapter. The adapter owns its
    canonical id (machine/arm/gripperN); a declared id that disagrees with it
    is a declaration error — fail fast, before anything moves.
    """
    reg = DeviceRegistry()
    for device_id, spec in world_spec.items():
        kind = spec["kind"]
        if kind == "cnc":
            kwargs = {} if machine_duration is None else {"duration": machine_duration}
            dev = MachineDevice(world, **kwargs)
        elif kind == "robot":
            # `is None`, not `or`: 0 is a legitimate duration meaning instant,
            # and `--arm-duration 0` was being silently replaced by the default.
            dev = ArmDevice(world, duration=(
                MOTION_DURATION if arm_duration is None else arm_duration))
        elif kind == "gripper":
            dev = GripperDevice(device_id, world, duration=(
                MOTION_DURATION if gripper_duration is None else gripper_duration))
        else:
            raise ValueError(f"unknown world device kind {kind!r} for {device_id!r}")
        if dev.id != device_id:
            raise ValueError(
                f"world device {device_id!r} (kind {kind!r}) builds adapter "
                f"with id {dev.id!r} — declared id must match the adapter"
            )
        reg.register(dev)
    return reg


def build_driver(
    world_spec: Mapping[str, Mapping[str, Any]],
    *,
    resolver_name: str,
    parts: List[Part],
    machine_duration: Optional[float] = None,
    arm_duration: Optional[float] = None,
    gripper_duration: Optional[float] = None,
) -> Any:
    """Compose build_world + build_registry into a WorldPhaseDriver.

    Imported lazily: WorldPhaseDriver lives in world.server_driver, which
    depends on petri.server, which depends on petri.scenarios, which imports
    this module — a module-level import here would cycle.
    """
    from world.petri_driver import NoopResolver
    from world.server_driver import WorldPhaseDriver

    w = build_world(world_spec, parts=parts)
    resolver = None if resolver_name == "executor" else NoopResolver()
    return WorldPhaseDriver(w, world_spec=world_spec, resolver=resolver,
                            machine_duration=machine_duration,
                            arm_duration=arm_duration,
                            gripper_duration=gripper_duration)
