"""World-model simulated adapters, provenance, and the trust barrier."""
import pytest

from device import (
    ArmDevice, Command, CommandStatus, GripperDevice, MachineDevice,
)
from world import (
    DERIVED, OBSERVED, ArmPos, CNC, Part, PartState, Vise, World,
    mark_observed, override, provenance_of, trust_error,
)


def ready_cnc():
    w = World(
        cnc=CNC(
            bay1=Vise("vA", part=Part("p1", PartState.RAW)),
            bay2=Vise("vB", part=Part("p2", PartState.RAW)),
        )
    )
    w.cnc.chuck = True
    w.cnc.door = False
    return w


# --------------------------------------------------------------------------- #
# machine                                                                      #
# --------------------------------------------------------------------------- #
def test_machine_run_advances_parts():
    w = ready_cnc()
    m = MachineDevice(w)
    handle = m.issue(Command("run"))
    assert handle.status() is CommandStatus.SUCCEEDED
    assert w.cnc.bay1.part.state is PartState.SEMI
    assert w.cnc.bay2.part.state is PartState.SEMI
    assert w.cnc.machining is False


def test_machine_run_door_open_fails():
    w = ready_cnc()
    w.cnc.door = True
    m = MachineDevice(w)
    handle = m.issue(Command("run"))
    assert handle.status() is CommandStatus.FAILED
    assert handle.result().message == "CNC door is open"


def test_machine_run_chuck_released_fails():
    w = ready_cnc()
    w.cnc.chuck = False
    m = MachineDevice(w)
    handle = m.issue(Command("run"))
    assert handle.status() is CommandStatus.FAILED


def test_machine_run_single_bay_fails():
    w = World(cnc=CNC(bay1=Vise("vA", part=Part("p1", PartState.RAW))))
    w.cnc.chuck = True
    m = MachineDevice(w)
    handle = m.issue(Command("run"))
    assert handle.status() is CommandStatus.FAILED


def test_door_and_chuck_effects():
    w = ready_cnc()
    m = MachineDevice(w)
    m.issue(Command("door", {"action": "open"}))
    assert w.cnc.door is True
    m.issue(Command("door", {"action": "close"}))
    assert w.cnc.door is False
    m.issue(Command("chuck", {"action": "release"}))
    assert w.cnc.chuck is False
    m.issue(Command("chuck", {"action": "clamp"}))
    assert w.cnc.chuck is True


# --------------------------------------------------------------------------- #
# arm                                                                          #
# --------------------------------------------------------------------------- #
def test_moveJ_and_moveL_share_effect():
    w = World(cnc=CNC())
    a = ArmDevice(w)
    a.issue(Command("moveJ", {"target": "cnc"}))
    assert w.arm.position is ArmPos.CNC
    a.issue(Command("moveL", {"target": "source"}))
    assert w.arm.position is ArmPos.SOURCE


def test_move_already_there_succeeds_as_a_no_op():
    w = World(cnc=CNC())
    a = ArmDevice(w)
    handle = a.issue(Command("moveJ", {"target": "station"}))
    assert handle.status() is CommandStatus.SUCCEEDED
    assert w.arm.position is ArmPos.STATION


def test_move_unknown_target_fails():
    w = World(cnc=CNC())
    a = ArmDevice(w)
    handle = a.issue(Command("moveJ", {"target": "mars"}))
    assert handle.status() is CommandStatus.FAILED


# --------------------------------------------------------------------------- #
# gripper                                                                      #
# --------------------------------------------------------------------------- #
def test_grasp_and_release_at_station():
    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1", PartState.RAW)))
    g = GripperDevice("gripper1", w)
    part = w.station.part

    g.issue(Command("grasp"))
    assert w.arm.gripper1 is part
    assert w.station.part is None

    g.issue(Command("release"))
    assert w.arm.gripper1 is None
    assert w.station.part is part


def test_grasp_at_source_release_at_output():
    done = Part("r1", PartState.DONE)
    w = World(cnc=CNC(), source=[done])
    a = ArmDevice(w)
    g = GripperDevice("gripper2", w)

    a.issue(Command("moveJ", {"target": "source"}))
    g.issue(Command("grasp"))
    assert w.arm.gripper2 is done
    assert w.source == []

    a.issue(Command("moveJ", {"target": "output"}))
    g.issue(Command("release"))
    assert w.arm.gripper2 is None
    assert w.output == [done]
    w = World(cnc=CNC(), station=Vise("vS"))
    g = GripperDevice("gripper1", w)
    handle = g.issue(Command("grasp"))
    assert handle.status() is CommandStatus.FAILED


def test_grasp_requires_an_empty_gripper():
    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1")))
    g = GripperDevice("gripper1", w)
    g.issue(Command("grasp"))
    handle = g.issue(Command("grasp"))
    assert handle.status() is CommandStatus.FAILED


def test_release_requires_a_full_gripper():
    """The counterpart precondition — the reason these are two commands and
    not one with a direction argument."""
    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1")))
    g = GripperDevice("gripper1", w)
    handle = g.issue(Command("release"))
    assert handle.status() is CommandStatus.FAILED


def test_grasp_and_release_are_separate_capabilities():
    """Each is declarable, provisionable and refusable on its own: a device
    that can hold but not let go is a thing a real cell can have."""
    from device.base import CapabilityError, DeviceRegistry, UnknownCommand, provision

    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1")))
    g = GripperDevice("gripper1", w)
    assert g.supported_commands() == {"grasp", "release"}

    registry = DeviceRegistry()
    registry.register(g)
    provision(registry, {"gripper1": {"grasp", "release"}})   # must not raise

    g._capabilities.discard("release")
    with pytest.raises(UnknownCommand):
        g.issue(Command("release"))
    with pytest.raises(CapabilityError):
        provision(registry, {"gripper1": {"grasp", "release"}})


# --------------------------------------------------------------------------- #
# provenance                                                                   #
# --------------------------------------------------------------------------- #
def test_simulated_effects_mark_derived():
    w = ready_cnc()
    MachineDevice(w).issue(Command("run"))
    assert provenance_of(w, "cnc", "machining") is DERIVED
    assert provenance_of(w, "part", "p1", "state") is DERIVED

    w = World(cnc=CNC())
    ArmDevice(w).issue(Command("moveJ", {"target": "cnc"}))
    assert provenance_of(w, "arm", "position") is DERIVED


def test_untouched_state_is_observed():
    w = ready_cnc()
    assert provenance_of(w, "cnc", "door") is OBSERVED


# --------------------------------------------------------------------------- #
# trust barrier                                                                #
# --------------------------------------------------------------------------- #
def _after_run(w):
    MachineDevice(w).issue(Command("run"))


def _run_trust(w, real=True):
    """The barrier check as its caller will make it: the paths come from
    the device that owns the command, never from a separate table."""
    m = MachineDevice(w)
    return trust_error(w, real=real, command_name="run",
                       paths=m.precondition_paths(Command("run")))


def test_trust_blocks_real_on_derived():
    w = ready_cnc()
    _after_run(w)
    err = _run_trust(w)
    assert err is not None
    assert "machining" in err


def test_trust_never_blocks_simulated():
    w = ready_cnc()
    _after_run(w)
    assert _run_trust(w, real=False) is None


def test_observe_unlocks():
    w = ready_cnc()
    _after_run(w)
    mark_observed(w, "cnc", "machining")
    assert _run_trust(w) is None


def test_override_unlocks_and_logs():
    w = ready_cnc()
    _after_run(w)
    override(w, "cnc", "machining", reason="operator verified")
    assert _run_trust(w) is None
    assert w.overrides[("cnc", "machining")] == "operator verified"


def test_trust_blocks_grasp_on_derived_arm_position():
    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1", PartState.RAW)))
    ArmDevice(w).issue(Command("moveJ", {"target": "cnc"}))
    g = GripperDevice("gripper1", w)
    err = trust_error(w, real=True, command_name="grasp",
                      paths=g.precondition_paths(Command("grasp")))
    assert err is not None
    assert "arm." in err


def test_gripper_paths_name_their_own_jaw():
    w = World(cnc=CNC())
    paths = GripperDevice("gripper2", w).precondition_paths(Command("grasp"))
    assert ("arm", "gripper2") in paths
    assert ("arm", "gripper1") not in paths


def test_fork_move_consults_the_supports():
    """A fork move transfers a vise, so its paths include the fork and every
    support it could touch; a plain move consults only the arm."""
    w = World(cnc=CNC())
    arm = ArmDevice(w)
    plain = set(arm.precondition_paths(Command("moveL", {"target": "cnc"})))
    fork = set(arm.precondition_paths(
        Command("moveL", {"target": "cnc", "tcp": "fork"})))
    assert ("station",) not in plain
    assert {("arm", "fork"), ("station",),
            ("cnc", "bay1"), ("cnc", "bay2")} <= fork


def test_fork_transfer_marks_the_support_derived():
    """The transfer moves a vise on or off a support — the trust barrier
    must see that support as simulated state, not just the fork."""
    w = World(cnc=CNC(bay1=Vise("vA")))
    arm = ArmDevice(w)

    handle = arm.issue(Command("moveL", {"target": "cnc", "tcp": "fork"}))
    assert handle.status() is CommandStatus.SUCCEEDED
    assert provenance_of(w, "cnc", "bay1") is DERIVED

    handle = arm.issue(Command("moveL", {"target": "station", "tcp": "fork"}))
    assert handle.status() is CommandStatus.SUCCEEDED
    assert provenance_of(w, "station") is DERIVED


def test_timed_command_whose_effect_raises_fails_instead_of_hanging():
    """A world-model violation raised by `complete` is this device's way of
    reporting a would-be-dangerous action. It must terminate the handle: if
    it escapes the driving task, no waiter ever resolves and the instance
    holding that phase stays RUNNING forever."""
    import asyncio

    from device.world import WorldDevice

    class Exploding(WorldDevice):
        def complete(self, command):
            raise AssertionError("arm is not idle")

    async def scenario():
        dev = Exploding("boom", {"go"}, World(cnc=CNC()),
                        duration=0.05, progress_steps=1)
        handle = dev.issue(Command("go"))
        return await asyncio.wait_for(handle.wait(), timeout=2.0)

    result = asyncio.run(scenario())
    assert result.status is CommandStatus.FAILED
    assert "arm is not idle" in result.message


def test_arm_accepts_a_move_to_where_it_already_is():
    """A declared chain names its targets unconditionally, so a redundant
    moveL must succeed as a no-op — the world model already treats it that
    way, and refusing here would fail the instance."""
    from device.world import ArmDevice

    w = World(cnc=CNC())
    arm = ArmDevice(w)                      # starts at STATION
    assert w.arm.position is ArmPos.STATION

    handle = arm.issue(Command("moveL", {"target": "station"}))

    assert handle.status() is CommandStatus.SUCCEEDED
    assert w.arm.position is ArmPos.STATION


def test_zero_duration_world_violation_fails_the_handle_not_the_caller():
    """The synchronous (zero-duration) path reports a world-model violation
    exactly as the timed path does: a FAILED handle, never a raw exception.
    Headless always runs zero durations — an escape here killed the whole
    run where server mode failed one instance."""
    from device.world import ArmDevice

    w = World(cnc=CNC())                    # no vise anywhere
    arm = ArmDevice(w)                      # duration 0 → synchronous
    handle = arm.issue(Command("moveL", {"target": "cnc", "tcp": "fork"}))

    assert handle.status() is CommandStatus.FAILED
    assert "no vise in either CNC bay" in handle.result().message
    assert w.arm.idle                       # begin's MOVING was undone


def test_cancelled_run_does_not_wedge_the_machine():
    """`begin` latches `machining`; only `complete` cleared it. A cancelled
    run must release it, or door/chuck/run are refused forever."""
    import asyncio

    w = ready_cnc()
    m = MachineDevice(w, duration=0.2)

    async def scenario():
        handle = m.issue(Command("run"))
        await asyncio.sleep(0.05)
        assert w.cnc.machining is True
        handle.cancel()
        await asyncio.sleep(0.05)           # let the drive task unwind
        assert handle.status() is CommandStatus.CANCELED
        assert w.cnc.machining is False
        # A cancelled run machined nothing.
        assert w.cnc.bay1.part.state is PartState.RAW
        door = m.issue(Command("door", {"action": "open"}))
        result = await asyncio.wait_for(door.wait(), timeout=2.0)
        assert result.status is CommandStatus.SUCCEEDED

    asyncio.run(scenario())


def test_arm_motion_is_observable_and_refuses_concurrent_commands():
    """A timed move holds the arm MOVING for its whole flight: the 'arm is
    not idle' preconditions must see the motion, or a concurrent grasp
    checks stale state at the old pose."""
    import asyncio

    w = World(cnc=CNC(), source=[Part("p1")])
    arm = ArmDevice(w, duration=0.2)
    grip = GripperDevice("gripper1", w)

    async def scenario():
        handle = arm.issue(Command("moveL", {"target": "source"}))
        await asyncio.sleep(0.05)
        assert not w.arm.idle               # the flight is visible
        refused = arm.issue(Command("moveL", {"target": "cnc"}))
        assert refused.status() is CommandStatus.FAILED
        assert "arm is not idle" in refused.result().message
        grasp = grip.issue(Command("grasp"))
        assert grasp.status() is CommandStatus.FAILED
        result = await asyncio.wait_for(handle.wait(), timeout=2.0)
        assert result.status is CommandStatus.SUCCEEDED
        assert w.arm.idle and w.arm.position is ArmPos.SOURCE

    asyncio.run(scenario())
