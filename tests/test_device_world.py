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


def test_declared_commands_bypass_the_transition_side_table():
    """A transition that declares its commands resolves by substitution, not
    by TRANSITION_CMD projection — even while it still has an entry there.
    That is what makes the migration per-transition."""
    from petri.builder import Flow, consume, emit
    from petri.engine import PetriEngine
    from petri.net import DeviceCommand, Phase
    from petri.tokens import ResourceToken, Token
    from world.petri_driver import TRANSITION_CMD, ExecutorResolver

    f = Flow()
    f.place("source"); f.place("holding"); f.place("gripper_free")
    t = f.transition(
        "pick",                                  # still in TRANSITION_CMD
        consume=[consume("source", "part"), consume("gripper_free", "gripper")],
        produce=[emit("holding", "part")],
        static_phases=[
            Phase("arm.moveL",
                  command=DeviceCommand("arm", "moveL", {"target": "source"})),
            Phase("$gripper.grasp",
                  command=DeviceCommand("$gripper", "grasp", {"action": "grip"})),
        ],
    )
    assert "pick" in TRANSITION_CMD          # the legacy path is still there

    lease = ResourceToken(resource_type="gripper", resource_id="G2",
                          data={"device": "gripper2"})
    binding = PetriEngine.binding_for(t, [Token(kind="part"), lease])

    # world=None proves the declared path never consults world state.
    phases = ExecutorResolver().get_phases(t, None, binding)

    assert [p.command.device_id for p in phases] == ["arm", "gripper2"]
    assert [p.name for p in phases] == ["arm.moveL", "gripper2.grasp"]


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
