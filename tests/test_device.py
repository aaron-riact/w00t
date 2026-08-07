"""Device port contract: Command, CommandHandle, Device, Registry, provision."""
import asyncio

import pytest

from device import (
    Command, CommandStatus,
    CapabilityError, Device, DeviceError, DeviceRegistry,
    UnknownCommand, UnknownDevice, provision,
)
from device.mock import MockDevice


def run(coro):
    return asyncio.run(coro)


def test_handle_succeeds_with_progress():
    async def scenario():
        dev = MockDevice("gripper1", {"grip"}, duration=0.05, progress_steps=3)
        handle = dev.issue(Command("grip"))
        assert handle.status() is CommandStatus.ACCEPTED

        events = [ev async for ev in handle.events()]
        result = await handle.wait()

        assert result.status is CommandStatus.SUCCEEDED
        assert handle.status() is CommandStatus.SUCCEEDED
        assert [e.status for e in events][-1] is CommandStatus.SUCCEEDED
        assert events[-1].progress == 1.0
        assert handle.progress() == 1.0

    run(scenario())


def test_handle_fault_fails_with_reason():
    async def scenario():
        dev = MockDevice("machine", {"run"}, faults={"run": "door interlock open"})
        handle = dev.issue(Command("run"))
        result = await handle.wait()
        assert result.status is CommandStatus.FAILED
        assert result.message == "door interlock open"
        assert handle.status() is CommandStatus.FAILED

    run(scenario())


def test_cancel():
    async def scenario():
        dev = MockDevice("arm", {"moveJ"}, duration=1.0, progress_steps=1000)
        handle = dev.issue(Command("moveJ"))
        handle.cancel()
        result = await handle.wait()
        assert result.status is CommandStatus.CANCELED
        assert handle.status() is CommandStatus.CANCELED

    run(scenario())


def test_unknown_command_rejected():
    dev = MockDevice("machine", {"run"})
    with pytest.raises(UnknownCommand):
        dev.issue(Command("fly"))


def test_supported_commands_are_capabilities():
    dev = MockDevice("machine", {"run", "door"})
    assert dev.supported_commands() == {"run", "door"}


def test_registry_register_get_unknown():
    reg = DeviceRegistry()
    dev = MockDevice("machine", {"run"})
    reg.register(dev)
    assert reg.get("machine") is dev
    assert reg.has("machine")
    with pytest.raises(UnknownDevice):
        reg.get("nope")


def test_registry_duplicate_rejected():
    reg = DeviceRegistry()
    reg.register(MockDevice("machine", {"run"}))
    with pytest.raises(DeviceError):
        reg.register(MockDevice("machine", {"run"}))


def test_provision_binds_and_validates():
    reg = DeviceRegistry()
    reg.register(MockDevice("machine", {"run", "door"}))
    provision(reg, {"machine": {"run", "door"}})
    assert reg.is_bound("machine")


def test_provision_unknown_device_raises():
    reg = DeviceRegistry()
    with pytest.raises(UnknownDevice):
        provision(reg, {"machine": {"run"}})


def test_provision_missing_capability_raises():
    reg = DeviceRegistry()
    reg.register(MockDevice("machine", {"run"}))
    with pytest.raises(CapabilityError):
        provision(reg, {"machine": {"run", "fly"}})


def test_provision_partial_failure_binds_nothing():
    reg = DeviceRegistry()
    reg.register(MockDevice("machine", {"run"}))
    with pytest.raises(CapabilityError):
        provision(reg, {"machine": {"run", "fly"}})
    assert not reg.is_bound("machine")


def test_mock_registry_satisfies_a_nets_declared_requirements():
    """`net.devices` (id -> required commands) is already exactly what a
    stand-in needs, so a configuration with no backend can be provisioned
    and dispatched through like any other."""
    from device.mock import mock_registry

    reg = mock_registry({"arm": {"moveJ", "moveL"}, "gripper1": {"grasp"}})

    provision(reg, {"arm": {"moveL"}, "gripper1": {"grasp"}})   # must not raise
    assert {d.id for d in reg.devices()} == {"arm", "gripper1"}
    assert reg.is_bound("arm") and reg.is_bound("gripper1")
    assert reg.get("arm").supported_commands() == {"moveJ", "moveL"}
    # Never claims to be moving world state.
    assert reg.get("arm").provider == "stand-in (no backend)"


def test_mock_registry_provisioning_still_fails_on_a_missing_capability():
    from device.mock import mock_registry

    reg = mock_registry({"arm": {"moveL"}})
    with pytest.raises(CapabilityError):
        provision(reg, {"arm": {"moveL", "grasp"}})
