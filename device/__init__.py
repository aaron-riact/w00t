"""Device layer — the convergence seam between the petri runtime and hardware.

`base` defines the port contract (Command, CommandHandle, Device,
DeviceRegistry, provision). Concrete devices live alongside: `mock`
is a test double, `world` provides simulated adapters over the shared
world model.
"""
from .base import (
    Command,
    CommandEvent,
    CommandHandle,
    CommandResult,
    CommandStatus,
    CapabilityError,
    Device,
    DeviceError,
    DeviceRegistry,
    DeviceUnavailable,
    PreconditionError,
    UnknownCommand,
    UnknownDevice,
    provision,
)
from .world import (
    ArmDevice,
    GripperDevice,
    MachineDevice,
    WorldDevice,
)

from world import CommandBlocked

__all__ = [
    "Command",
    "CommandBlocked",
    "CommandEvent",
    "CommandHandle",
    "CommandResult",
    "CommandStatus",
    "CapabilityError",
    "Device",
    "DeviceError",
    "DeviceRegistry",
    "DeviceUnavailable",
    "PreconditionError",
    "UnknownCommand",
    "UnknownDevice",
    "provision",
    "ArmDevice",
    "GripperDevice",
    "MachineDevice",
    "WorldDevice",
]
