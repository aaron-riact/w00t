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


def test_move_already_there_fails():
    w = World(cnc=CNC())
    a = ArmDevice(w)
    handle = a.issue(Command("moveJ", {"target": "station"}))
    assert handle.status() is CommandStatus.FAILED


def test_move_unknown_target_fails():
    w = World(cnc=CNC())
    a = ArmDevice(w)
    handle = a.issue(Command("moveJ", {"target": "mars"}))
    assert handle.status() is CommandStatus.FAILED


# --------------------------------------------------------------------------- #
# gripper                                                                      #
# --------------------------------------------------------------------------- #
def test_grasp_grip_and_release_at_station():
    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1", PartState.RAW)))
    g = GripperDevice("gripper1", w)
    part = w.station.part

    g.issue(Command("grasp", {"action": "grip"}))
    assert w.arm.gripper1 is part
    assert w.station.part is None

    g.issue(Command("grasp", {"action": "release"}))
    assert w.arm.gripper1 is None
    assert w.station.part is part


def test_grasp_grip_at_source_release_at_output():
    done = Part("r1", PartState.DONE)
    w = World(cnc=CNC(), source=[done])
    a = ArmDevice(w)
    g = GripperDevice("gripper2", w)

    a.issue(Command("moveJ", {"target": "source"}))
    g.issue(Command("grasp", {"action": "grip"}))
    assert w.arm.gripper2 is done
    assert w.source == []

    a.issue(Command("moveJ", {"target": "output"}))
    g.issue(Command("grasp", {"action": "release"}))
    assert w.arm.gripper2 is None
    assert w.output == [done]
    w = World(cnc=CNC(), station=Vise("vS"))
    g = GripperDevice("gripper1", w)
    handle = g.issue(Command("grasp", {"action": "grip"}))
    assert handle.status() is CommandStatus.FAILED


def test_grasp_grip_empty_gripper_check():
    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1")))
    g = GripperDevice("gripper1", w)
    g.issue(Command("grasp", {"action": "grip"}))
    handle = g.issue(Command("grasp", {"action": "grip"}))
    assert handle.status() is CommandStatus.FAILED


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


def test_trust_blocks_real_on_derived():
    w = ready_cnc()
    _after_run(w)
    err = trust_error(w, real=True, command_name="run")
    assert err is not None
    assert "machining" in err


def test_trust_never_blocks_simulated():
    w = ready_cnc()
    _after_run(w)
    assert trust_error(w, real=False, command_name="run") is None


def test_observe_unlocks():
    w = ready_cnc()
    _after_run(w)
    mark_observed(w, "cnc", "machining")
    assert trust_error(w, real=True, command_name="run") is None


def test_override_unlocks_and_logs():
    w = ready_cnc()
    _after_run(w)
    override(w, "cnc", "machining", reason="operator verified")
    assert trust_error(w, real=True, command_name="run") is None
    assert w.overrides[("cnc", "machining")] == "operator verified"


def test_trust_blocks_grasp_on_derived_arm_position():
    w = World(cnc=CNC(), station=Vise("vS", part=Part("p1", PartState.RAW)))
    ArmDevice(w).issue(Command("moveJ", {"target": "cnc"}))
    err = trust_error(w, real=True, command_name="grasp")
    assert err is not None
    assert "arm." in err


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
    from world.petri_driver import bind_phase

    phase = Phase(
        name="$gripper.grasp", duration=1,
        command=DeviceCommand("$gripper", "grasp", {"action": "grip"}),
    )
    bound = bind_phase(phase, {"gripper": _gripper_lease("gripper2")})

    assert bound.command.device_id == "gripper2"
    assert bound.command.name == "grasp"
    assert bound.command.args == {"action": "grip"}
    assert bound.name == "gripper2.grasp"     # auto-derived name follows


def test_bind_phase_passes_through_literal_and_commandless_phases():
    from petri.net import DeviceCommand, Phase
    from world.petri_driver import bind_phase

    literal = Phase("machine.run", command=DeviceCommand("machine", "run"))
    plain = Phase("soak", duration=3)
    assert bind_phase(literal, {}) is literal
    assert bind_phase(plain, {}) is plain


def test_bind_phase_rejects_an_unbound_or_deviceless_variable():
    """Naming a device the net did not allocate is a declaration error, not a
    silent dispatch to the wrong endpoint."""
    from petri.tokens import Token
    from petri.net import DeviceCommand, Phase
    from world.petri_driver import bind_phase

    phase = Phase("$gripper.grasp", command=DeviceCommand("$gripper", "grasp"))

    with pytest.raises(ValueError, match="binds no variable 'gripper'"):
        bind_phase(phase, {"robot": _gripper_lease()})

    with pytest.raises(ValueError, match="declares no 'device'"):
        bind_phase(phase, {"gripper": Token(kind="part")})
