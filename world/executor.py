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


CompoundAction = Union[FetchVise, LoadRaw, Shuttle, ReturnVise, Extract, LoadSemi, Output, Process]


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


def _script(w: World, primitives: list) -> Generator[tuple[str, World], None, None]:
    for p in primitives:
        if isinstance(p, MoveTo) and w.arm.position == p.target:
            continue
        step(w, p)
        yield type(p).__name__, w


def execute(w: World, action: CompoundAction) -> Generator[tuple[str, World], None, None]:
    if isinstance(action, FetchVise):
        yield from _script(w, [
            MoveTo(ArmPos.CNC), PickVise(id=action.vise_id),
            MoveTo(ArmPos.STATION), PlaceVise(),
        ])
    elif isinstance(action, LoadRaw):
        g = _free_gripper(w)
        yield from _script(w, [
            MoveTo(ArmPos.SOURCE), PickSource(g),
            MoveTo(ArmPos.STATION), PlacePart(g),
        ])
    elif isinstance(action, (Shuttle, ReturnVise)):
        yield from _script(w, [
            MoveTo(ArmPos.STATION), PickVise(), MoveTo(ArmPos.CNC), PlaceVise(),
        ])
    elif isinstance(action, Process):
        step(w, Process())
        yield "Process", w
    elif isinstance(action, Extract):
        g = _free_gripper(w)
        yield from _script(w, [PickPart(g)])
    elif isinstance(action, LoadSemi):
        g = _gripper_with_part(w, "SEMI")
        yield from _script(w, [PlacePart(g)])
    elif isinstance(action, Output):
        g = _gripper_with_part(w, "DONE")
        yield from _script(w, [
            MoveTo(ArmPos.OUTPUT), PlaceOutput(g),
        ])
