from __future__ import annotations

from dataclasses import dataclass
from typing import Generator, Union

from world import (
    World, ArmPos, step, MoveTo, PickPart, PlacePart,
    PickSource, PlaceOutput, PickVise, PlaceVise, Process,
)


@dataclass
class FetchVise:
    vise_id: str


@dataclass
class LoadRaw:
    pass


@dataclass
class Shuttle:
    pass


@dataclass
class ReturnVise:
    pass


@dataclass
class Extract:
    pass


@dataclass
class LoadSemi:
    pass


@dataclass
class Output:
    pass


@dataclass
class ExtractOutput:
    """Pick a done part from the vise at station, then place at output."""
    pass


CompoundAction = Union[FetchVise, LoadRaw, Shuttle, ReturnVise, Extract, LoadSemi, Output, Process, ExtractOutput]


def _get_free_gripper(w) -> int:
    if w.arm.gripper1 is None:
        return 1
    if w.arm.gripper2 is None:
        return 2
    raise AssertionError("no free gripper")


def _gripper_with_part(w, state_name) -> int:
    for g, gr in [(1, w.arm.gripper1), (2, w.arm.gripper2)]:
        if gr is not None and gr.state.name == state_name:
            return g
    raise AssertionError(f"no gripper with {state_name}")


def gripper_prims(action: CompoundAction, g: int) -> list:
    """The primitive shape for `action` using gripper `g` — world-free.

    The count and order of primitives never depend on world state; only
    the gripper number does. This is the single source of truth for a
    plan's shape, so a phase preview can be computed without a world.

    Every CompoundAction variant needs a case here; an unmatched one raises
    rather than returning None into a caller's projection."""
    match action:
        case FetchVise():
            return [MoveTo(ArmPos.CNC), PickVise(id=action.vise_id),
                    MoveTo(ArmPos.STATION), PlaceVise()]
        case LoadRaw():
            return [MoveTo(ArmPos.SOURCE), PickSource(g),
                    MoveTo(ArmPos.STATION), PlacePart(g)]
        case Shuttle() | ReturnVise():
            return [MoveTo(ArmPos.STATION), PickVise(),
                    MoveTo(ArmPos.CNC), PlaceVise()]
        case Process():
            return [Process()]
        case Extract():
            return [PickPart(g)]
        case LoadSemi():
            return [PlacePart(g)]
        case Output():
            return [MoveTo(ArmPos.OUTPUT), PlaceOutput(g)]
        case ExtractOutput():
            return [MoveTo(ArmPos.OUTPUT), PlaceOutput(g),
                    MoveTo(ArmPos.STATION)]
        case _:
            raise TypeError(f"no primitive shape for {type(action).__name__}")


def _gripper_for(w: World, action: CompoundAction) -> int:
    """Pick the gripper `action` must use in `w` — the only world-dependent
    part of a plan. Non-gripper actions return 1 (unused)."""
    match action:
        case LoadRaw() | Extract():
            return _get_free_gripper(w)
        case LoadSemi():
            return _gripper_with_part(w, "SEMI")
        case Output() | ExtractOutput():
            return _gripper_with_part(w, "DONE")
    return 1


def plan(w: World, action: CompoundAction) -> list:
    return gripper_prims(action, _gripper_for(w, action))


def execute(w: World, action: CompoundAction) -> Generator[tuple[str, World], None, None]:
    for p in plan(w, action):
        step(w, p)
        yield type(p).__name__, w
