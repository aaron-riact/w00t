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


def _free_gripper(w) -> int:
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


def plan(w: World, action: CompoundAction) -> list:
    match action:
        case FetchVise():
            return [MoveTo(ArmPos.CNC), PickVise(id=action.vise_id),
                    MoveTo(ArmPos.STATION), PlaceVise()]
        case LoadRaw():
            g = _free_gripper(w)
            return [MoveTo(ArmPos.SOURCE), PickSource(g),
                    MoveTo(ArmPos.STATION), PlacePart(g)]
        case Shuttle() | ReturnVise():
            return [MoveTo(ArmPos.STATION), PickVise(),
                    MoveTo(ArmPos.CNC), PlaceVise()]
        case Process():
            return [Process()]
        case Extract():
            return [PickPart(_free_gripper(w))]
        case LoadSemi():
            return [PlacePart(_gripper_with_part(w, "SEMI"))]
        case Output():
            return [MoveTo(ArmPos.OUTPUT), PlaceOutput(_gripper_with_part(w, "DONE"))]
        case ExtractOutput():
            g = _free_gripper(w)
            return [PickPart(g), MoveTo(ArmPos.OUTPUT), PlaceOutput(g),
                    MoveTo(ArmPos.STATION)]


def execute(w: World, action: CompoundAction) -> Generator[tuple[str, World], None, None]:
    for p in plan(w, action):
        if isinstance(p, MoveTo) and w.arm.position == p.target:
            continue
        step(w, p)
        yield type(p).__name__, w
