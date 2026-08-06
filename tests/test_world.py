from world import (
    DERIVED, OBSERVED, World, CNC, Vise, Part, PartState, ArmPos,
    step, MoveTo, PickPart, PlacePart, PickSource, PlaceOutput,
    PickVise, PlaceVise, Process,
    advance_parts, mark_derived, mark_observed, override, provenance_of,
    run_precondition_error, trust_error,
)
import pytest


def test_move_to_cnc():
    w = World(cnc=CNC())
    step(w, MoveTo(ArmPos.CNC))
    assert w.arm.position == ArmPos.CNC


def test_move_to_same_position_is_a_no_op():
    """Commanding a move to where the arm already stands is accepted and
    changes nothing — real hardware takes the command happily, so callers
    never have to consult arm position before issuing one."""
    w = World(cnc=CNC())
    assert w.arm.position is ArmPos.STATION
    step(w, MoveTo(ArmPos.STATION))
    assert w.arm.position is ArmPos.STATION
    assert w.arm.idle


def test_pick_source():
    raw = Part("raw1")
    w = World(cnc=CNC(), source=[raw])
    step(w, MoveTo(ArmPos.SOURCE))
    step(w, PickSource(1))
    assert w.arm.gripper1 is raw
    assert len(w.source) == 0


def test_pick_source_empty_raises():
    w = World(cnc=CNC(), source=[])
    step(w, MoveTo(ArmPos.SOURCE))
    with pytest.raises(AssertionError):
        step(w, PickSource(1))


def test_pick_vise_from_station():
    v = Vise("v1")
    w = World(cnc=CNC(), station=v)
    step(w, PickVise())
    assert w.arm.fork is v
    assert w.station is None


def test_pick_vise_from_cnc():
    v = Vise("v1")
    w = World(cnc=CNC(bay1=v))
    step(w, MoveTo(ArmPos.CNC))
    step(w, PickVise())
    assert w.arm.fork is v
    assert w.cnc.bay1 is None


def test_pick_vise_prefers_bay1():
    vA = Vise("vA")
    vB = Vise("vB")
    w = World(cnc=CNC(bay1=vA, bay2=vB))
    step(w, MoveTo(ArmPos.CNC))
    step(w, PickVise())
    assert w.arm.fork is vA
    assert w.cnc.bay1 is None
    assert w.cnc.bay2 is vB


def test_place_vise_at_station():
    v = Vise("v1")
    w = World(cnc=CNC())
    w.arm.fork = v
    w.arm.position = ArmPos.STATION
    step(w, PlaceVise())
    assert w.station is v
    assert w.arm.fork is None


def test_place_vise_at_cnc():
    v = Vise("v1")
    w = World(cnc=CNC())
    w.arm.fork = v
    w.arm.position = ArmPos.CNC
    step(w, PlaceVise())
    assert w.cnc.bay1 is v
    assert w.arm.fork is None


def test_place_vise_at_cnc_prefers_empty_bay1():
    v = Vise("vA")
    w = World(cnc=CNC(bay2=Vise("existing")))
    w.arm.fork = v
    w.arm.position = ArmPos.CNC
    step(w, PlaceVise())
    assert w.cnc.bay1 is v
    assert w.cnc.bay2 is not None


def test_place_vise_on_occupied_station_raises():
    v = Vise("v1")
    w = World(cnc=CNC(), station=Vise("existing"))
    w.arm.fork = v
    with pytest.raises(AssertionError):
        step(w, PlaceVise())


def test_pick_vise_with_fork_full_raises():
    w = World(cnc=CNC(), station=Vise("v1"))
    w.arm.fork = Vise("other")
    with pytest.raises(AssertionError):
        step(w, PickVise())


def test_pick_vise_at_source_raises():
    w = World(cnc=CNC(), station=Vise("v1"))
    w.arm.position = ArmPos.SOURCE
    with pytest.raises(AssertionError):
        step(w, PickVise())


def test_pick_part_from_station_vise():
    p = Part("p1")
    v = Vise("v1", part=p)
    w = World(cnc=CNC(), station=v)
    step(w, PickPart(1))
    assert w.arm.gripper1 is p
    assert v.part is None


def test_pick_part_uses_gripper2():
    p = Part("p1")
    v = Vise("v1", part=p)
    w = World(cnc=CNC(), station=v)
    step(w, PickPart(2))
    assert w.arm.gripper2 is p
    assert v.part is None


def test_pick_part_no_vise_raises():
    w = World(cnc=CNC(), station=None)
    with pytest.raises(AssertionError):
        step(w, PickPart(1))


def test_pick_part_empty_vise_raises():
    w = World(cnc=CNC(), station=Vise("v1"))
    with pytest.raises(AssertionError):
        step(w, PickPart(1))


def test_place_part_into_station_vise():
    p = Part("p1")
    v = Vise("v1")
    w = World(cnc=CNC(), station=v)
    w.arm.gripper1 = p
    step(w, PlacePart(1))
    assert v.part is p
    assert w.arm.gripper1 is None


def test_place_part_on_occupied_vise_raises():
    v = Vise("v1", part=Part("existing"))
    w = World(cnc=CNC(), station=v)
    w.arm.gripper1 = Part("p1")
    with pytest.raises(AssertionError):
        step(w, PlacePart(1))


def test_place_part_empty_gripper_raises():
    w = World(cnc=CNC(), station=Vise("v1"))
    with pytest.raises(AssertionError):
        step(w, PlacePart(1))


def test_pick_part_at_cnc_raises():
    """pick_part only works at the station, not at CNC."""
    w = World(cnc=CNC(bay1=Vise("v1", part=Part("p1"))))
    step(w, MoveTo(ArmPos.CNC))
    with pytest.raises(AssertionError):
        step(w, PickPart(1))


def test_place_output():
    p = Part("p1", PartState.DONE)
    w = World(cnc=CNC())
    w.arm.gripper1 = p
    step(w, MoveTo(ArmPos.OUTPUT))
    step(w, PlaceOutput(1))
    assert w.output == [p]
    assert w.arm.gripper1 is None


def test_place_output_not_done_raises():
    p = Part("p1", PartState.SEMI)
    w = World(cnc=CNC())
    w.arm.gripper1 = p
    step(w, MoveTo(ArmPos.OUTPUT))
    with pytest.raises(AssertionError):
        step(w, PlaceOutput(1))


def test_place_output_empty_gripper_raises():
    w = World(cnc=CNC())
    step(w, MoveTo(ArmPos.OUTPUT))
    with pytest.raises(AssertionError):
        step(w, PlaceOutput(1))


def test_process_advances_raw_to_semi():
    vA = Vise("vA", part=Part("p1", PartState.RAW))
    vB = Vise("vB", part=Part("p2", PartState.RAW))
    w = World(cnc=CNC(bay1=vA, bay2=vB))
    step(w, Process())
    assert vA.part.state == PartState.SEMI
    assert vB.part.state == PartState.SEMI


def test_process_advances_semi_to_done():
    vA = Vise("vA", part=Part("p1", PartState.SEMI))
    vB = Vise("vB", part=Part("p2", PartState.SEMI))
    w = World(cnc=CNC(bay1=vA, bay2=vB))
    step(w, Process())
    assert vA.part.state == PartState.DONE
    assert vB.part.state == PartState.DONE


def test_process_advances_mixed():
    vA = Vise("vA", part=Part("p1", PartState.RAW))
    vB = Vise("vB", part=Part("p2", PartState.SEMI))
    w = World(cnc=CNC(bay1=vA, bay2=vB))
    step(w, Process())
    assert vA.part.state == PartState.SEMI
    assert vB.part.state == PartState.DONE


def test_process_idempotent_on_done():
    vA = Vise("vA", part=Part("p1", PartState.DONE))
    vB = Vise("vB", part=Part("p2", PartState.DONE))
    w = World(cnc=CNC(bay1=vA, bay2=vB))
    step(w, Process())
    assert vA.part.state == PartState.DONE
    assert vB.part.state == PartState.DONE


def test_process_not_enough_bays_raises():
    w = World(cnc=CNC(bay1=Vise("vA")))
    with pytest.raises(AssertionError):
        step(w, Process())


def test_full_cycle_one_part():
    vA = Vise("vA")
    vB = Vise("vB")
    raw1 = Part("raw1")
    w = World(cnc=CNC(bay1=vA, bay2=vB), source=[raw1])

    # vA to station
    step(w, MoveTo(ArmPos.CNC))
    step(w, PickVise())
    step(w, MoveTo(ArmPos.STATION))
    step(w, PlaceVise())

    # raw1 into vA
    step(w, MoveTo(ArmPos.SOURCE))
    step(w, PickSource(1))
    step(w, MoveTo(ArmPos.STATION))
    step(w, PlacePart(1))

    # vA back to CNC, process (raw → semi)
    step(w, PickVise())
    step(w, MoveTo(ArmPos.CNC))
    step(w, PlaceVise())
    step(w, Process())
    assert raw1.state == PartState.SEMI
    assert w.cnc.bay1 is vA
    assert w.cnc.bay1.part is raw1

    # vA back to station, extract semi part
    step(w, PickVise())
    step(w, MoveTo(ArmPos.STATION))
    step(w, PlaceVise())
    step(w, PickPart(1))
    assert w.arm.gripper1 is raw1
    assert w.station.part is None

    # Now we need raw1 back in a vise for second process (semi → done).
    # Place into vA, put vA back, process again.
    step(w, PlacePart(1))
    assert w.station.part is raw1
    assert w.arm.gripper1 is None

    step(w, PickVise())
    step(w, MoveTo(ArmPos.CNC))
    step(w, PlaceVise())
    step(w, Process())
    assert raw1.state == PartState.DONE

    # vA back to station, extract done part
    step(w, PickVise())
    step(w, MoveTo(ArmPos.STATION))
    step(w, PlaceVise())
    step(w, PickPart(1))

    # output the done part
    step(w, MoveTo(ArmPos.OUTPUT))
    step(w, PlaceOutput(1))
    assert w.output == [raw1]
    assert w.arm.gripper1 is None


def test_provenance_defaults_to_observed():
    w = World(cnc=CNC())
    assert provenance_of(w, "arm", "position") == OBSERVED
    assert provenance_of(w, "cnc", "door") == OBSERVED
    assert provenance_of(w, "cnc", "machining") == OBSERVED


def test_mark_derived_observed_and_override():
    w = World(cnc=CNC())
    mark_derived(w, "cnc", "door")
    assert provenance_of(w, "cnc", "door") == DERIVED
    mark_observed(w, "cnc", "door")
    assert provenance_of(w, "cnc", "door") == OBSERVED
    assert w.overrides == {}
    override(w, "cnc", "door", reason="sensor read")
    assert provenance_of(w, "cnc", "door") == OBSERVED
    assert w.overrides[("cnc", "door")] == "sensor read"


def test_run_precondition_error_reports_blocking_path():
    w = World(cnc=CNC(machining=True))
    err = run_precondition_error(w)
    assert err is not None and "machining" in err
    w = World(cnc=CNC(door=True))
    err = run_precondition_error(w)
    assert err is not None and "door" in err
    w = World(cnc=CNC(chuck=False))
    err = run_precondition_error(w)
    assert err is not None and "chuck" in err
    w = World(cnc=CNC(bay1=Vise("v1", Part("r", PartState.RAW)),
                      bay2=Vise("v2", Part("r2", PartState.RAW)),
                      chuck=True))
    assert run_precondition_error(w) is None


def test_trust_error_only_blocks_real_devices():
    w = World(cnc=CNC())
    mark_derived(w, "cnc", "door")
    msg = trust_error(w, real=True, command_name="run")
    assert msg is not None
    assert trust_error(w, real=False, command_name="run") is None
    mark_observed(w, "cnc", "door")
    assert trust_error(w, real=True, command_name="run") is None
    mark_derived(w, "cnc", "door")
    override(w, "cnc", "door", reason="verified by sight")
    assert trust_error(w, real=True, command_name="run") is None


def test_trust_error_ignores_paths_not_in_preconditions():
    w = World(cnc=CNC())
    mark_derived(w, "cnc", "part_count")
    assert trust_error(w, real=True, command_name="run") is None


def test_advance_parts_ages_bay_parts():
    p1 = Part("r1", PartState.RAW)
    p2 = Part("r2", PartState.SEMI)
    w = World(cnc=CNC(bay1=Vise("vA", p1), bay2=Vise("vB", p2)))
    advance_parts(w)
    assert p1.state == PartState.SEMI
    assert p2.state == PartState.DONE
    advance_parts(w)
    assert p1.state == PartState.DONE
    assert p2.state == PartState.DONE


def testgripper_prims_shape_is_world_free():
    """A plan's shape (count + order) never depends on world state — only
    the gripper number does. Canonical gripper 1 must match a fresh world."""
    from world.executor import (
        Extract, ExtractOutput, LoadRaw, LoadSemi, gripper_prims, plan,
    )

    fresh = World(cnc=CNC(bay1=Vise("vA"), bay2=Vise("vB")), station=Vise("vA"))
    assert gripper_prims(LoadRaw(), 1) == plan(fresh, LoadRaw())
    assert gripper_prims(Extract(), 1) == plan(fresh, Extract())
    assert len(gripper_prims(ExtractOutput(), 1)) == 3
    assert len(gripper_prims(LoadSemi(), 1)) == 1


def test_gripper_prims_is_total_over_compound_actions():
    """A CompoundAction with no case must raise, not return None — a silent
    None reaches the caller's projection and fails there instead."""
    from dataclasses import dataclass
    from world.executor import gripper_prims

    @dataclass
    class Unhandled:
        pass

    with pytest.raises(TypeError, match="no primitive shape"):
        gripper_prims(Unhandled(), 1)
