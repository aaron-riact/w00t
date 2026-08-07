from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Union


class PartState(Enum):
    RAW = auto()
    SEMI = auto()
    DONE = auto()


# State provenance. A value the simulator computed is DERIVED; a value fed
# back from real hardware (or set up by the operator) is OBSERVED. Missing
# provenance means OBSERVED. The trust barrier (see `trust_error`) refuses
# to let a real device depend on DERIVED state.
DERIVED = "derived"
OBSERVED = "observed"


class CommandBlocked(Exception):
    """A real command was refused: its preconditions touch derived state.

    Unlock paths: observe the state (mark it observed), simulate the
    interacting effect, or a logged override.
    """


class ArmPos(Enum):
    STATION = auto()
    CNC = auto()
    SOURCE = auto()
    OUTPUT = auto()


class ArmState(Enum):
    IDLE = auto()
    MOVING = auto()


@dataclass
class Part:
    id: str
    state: PartState = PartState.RAW


@dataclass
class Vise:
    id: str
    part: Part | None = None

    @property
    def designated_bay(self) -> str | None:
        if self.id == "vA":
            return "bay1"
        if self.id == "vB":
            return "bay2"
        return None


@dataclass
class CNC:
    machining: bool = False
    bay1: Vise | None = None
    bay2: Vise | None = None
    door: bool = False  # True = open, False = closed
    chuck: bool = False  # True = clamped, False = released

    @property
    def bays_occupied(self) -> bool:
        return self.bay1 is not None and self.bay2 is not None

    def _first_bay_with_vise(self) -> str | None:
        if self.bay1 is not None:
            return "bay1"
        if self.bay2 is not None:
            return "bay2"
        return None

    def _first_empty_bay(self) -> str | None:
        if self.bay1 is None:
            return "bay1"
        if self.bay2 is None:
            return "bay2"
        return None


@dataclass
class Arm:
    position: ArmPos = ArmPos.STATION
    state: ArmState = ArmState.IDLE
    fork: Vise | None = None
    gripper1: Part | None = None
    gripper2: Part | None = None

    @property
    def idle(self) -> bool:
        return self.state is ArmState.IDLE

    def gripper(self, n: int) -> Part | None:
        return self.gripper1 if n == 1 else self.gripper2

    def set_gripper(self, n: int, part: Part | None) -> None:
        if n == 1:
            self.gripper1 = part
        else:
            self.gripper2 = part


@dataclass
class World:
    cnc: CNC
    station: Vise | None = None
    source: list[Part] = field(default_factory=list)
    output: list[Part] = field(default_factory=list)
    arm: Arm = field(default_factory=Arm)
    # Provenance per state path (e.g. ("cnc", "door") -> DERIVED/OBSERVED).
    # Missing entry = OBSERVED. Maintained by the device layer: simulated
    # adapters mark DERIVED, real device feedback marks OBSERVED.
    provenance: dict[tuple, str] = field(default_factory=dict)
    # Logged overrides: path -> reason. A DERIVED path with an override is
    # allowed to gate a real command (explicit, auditable).
    overrides: dict[tuple, str] = field(default_factory=dict)


def mark_derived(w: World, *path: str) -> None:
    w.provenance[path] = DERIVED


def mark_observed(w: World, *path: str) -> None:
    """Operator verified the state physically; clear any override."""
    w.provenance[path] = OBSERVED
    w.overrides.pop(path, None)


def provenance_of(w: World, *path: str) -> str:
    return w.provenance.get(path, OBSERVED)


def override(w: World, *path: str, reason: str) -> None:
    """Explicitly allow a real command to depend on this derived state."""
    w.overrides[path] = reason


def precondition_paths(command_name: str) -> tuple:
    """State paths a command's preconditions consult, for the trust barrier."""
    if command_name == "run":
        return (("cnc", "machining"), ("cnc", "door"), ("cnc", "chuck"),
                ("cnc", "bay1"), ("cnc", "bay2"))
    if command_name in ("door", "chuck"):
        return (("cnc", "machining"),)
    if command_name in ("moveJ", "moveL"):
        return (("arm", "state"), ("arm", "position"))
    if command_name in ("grasp", "release"):
        return (("arm", "state"), ("arm", "position"), ("station",),
                ("source",), ("output",), ("arm", "gripper1"),
                ("arm", "gripper2"))
    return ()


def trust_error(w: World, *, real: bool, command_name: str) -> str | None:
    """Why a *real* command may not proceed, or None if it may.

    Simulated commands are never blocked. A real command is blocked if any
    of its precondition paths is derived and not overridden. Unlock: observe
    the state (`mark_observed`), or override it explicitly (`override`).
    """
    if not real:
        return None
    for path in precondition_paths(command_name):
        if provenance_of(w, *path) is DERIVED and path not in w.overrides:
            return (
                f"{command_name} depends on derived state "
                f"{'.'.join(path)} — observe it, simulate the interacting "
                f"effect, or override"
            )
    return None


def advance_parts(w: World) -> None:
    """Machine every part in an occupied CNC bay one step."""
    for bay in (w.cnc.bay1, w.cnc.bay2):
        if bay is not None and bay.part is not None:
            p = bay.part
            if p.state is PartState.RAW:
                p.state = PartState.SEMI
            elif p.state is PartState.SEMI:
                p.state = PartState.DONE


def run_precondition_error(w: World) -> str | None:
    """Why `machine.run` may not proceed, or None if it may."""
    if w.cnc.machining:
        return "CNC is already machining"
    if w.cnc.door:
        return "CNC door is open"
    if not w.cnc.chuck:
        return "CNC chuck is released"
    if not w.cnc.bays_occupied:
        return "both CNC bays must be occupied"
    return None


@dataclass
class MoveTo:
    target: ArmPos


@dataclass
class PickPart:
    gripper: int


@dataclass
class PlacePart:
    gripper: int


@dataclass
class PickSource:
    gripper: int


@dataclass
class PlaceOutput:
    gripper: int


@dataclass
class PickVise:
    id: str | None = None  # which vise to pick (None = auto, first available)


@dataclass
class PlaceVise:
    pass  # places in designated bay: vA→bay1, vB→bay2


@dataclass
class Process:
    pass


Action = Union[MoveTo, PickPart, PlacePart, PickSource, PlaceOutput, PickVise, PlaceVise, Process]


def step(w: World, a: Action) -> World:
    if isinstance(a, MoveTo):
        assert w.arm.idle, "arm is not idle"
        # Moving to where the arm already stands is a no-op, not a violation —
        # real hardware accepts the command happily. Callers therefore never
        # need to consult arm position before issuing a move.
        if a.target != w.arm.position:
            w.arm.state = ArmState.MOVING
            w.arm.position = a.target
            w.arm.state = ArmState.IDLE

    elif isinstance(a, PickPart):
        assert w.arm.idle, "arm is not idle"
        assert w.arm.position is ArmPos.STATION, "arm not at station"
        assert 1 <= a.gripper <= 2
        assert w.arm.gripper(a.gripper) is None, f"gripper {a.gripper} not empty"
        assert w.station is not None, "no vise at station"
        assert w.station.part is not None, "vise at station is empty"
        part = w.station.part
        w.station.part = None
        w.arm.set_gripper(a.gripper, part)

    elif isinstance(a, PlacePart):
        assert w.arm.idle, "arm is not idle"
        assert w.arm.position is ArmPos.STATION, "arm not at station"
        assert 1 <= a.gripper <= 2
        assert w.arm.gripper(a.gripper) is not None, f"gripper {a.gripper} is empty"
        assert w.station is not None, "no vise at station"
        assert w.station.part is None, "vise at station is occupied"
        w.station.part = w.arm.gripper(a.gripper)
        w.arm.set_gripper(a.gripper, None)

    elif isinstance(a, PickSource):
        assert w.arm.idle, "arm is not idle"
        assert w.arm.position is ArmPos.SOURCE, "arm not at source"
        assert 1 <= a.gripper <= 2
        assert w.arm.gripper(a.gripper) is None, f"gripper {a.gripper} not empty"
        assert w.source, "source is empty"
        w.arm.set_gripper(a.gripper, w.source.pop(0))

    elif isinstance(a, PlaceOutput):
        assert w.arm.idle, "arm is not idle"
        assert w.arm.position is ArmPos.OUTPUT, "arm not at output"
        assert 1 <= a.gripper <= 2
        part = w.arm.gripper(a.gripper)
        assert part is not None, f"gripper {a.gripper} is empty"
        assert part.state is PartState.DONE, f"part {part.id} is not done"
        w.output.append(part)
        w.arm.set_gripper(a.gripper, None)

    elif isinstance(a, PickVise):
        assert w.arm.idle, "arm is not idle"
        assert w.arm.fork is None, "fork already holding a vise"
        if w.arm.position is ArmPos.STATION:
            assert w.station is not None, "no vise at station"
            if a.id is not None:
                assert w.station.id == a.id, f"vise {a.id} not at station"
            w.arm.fork = w.station
            w.station = None
        elif w.arm.position is ArmPos.CNC:
            if a.id is not None:
                bay = ("bay1" if w.cnc.bay1 is not None and w.cnc.bay1.id == a.id
                       else "bay2" if w.cnc.bay2 is not None and w.cnc.bay2.id == a.id
                       else None)
                assert bay is not None, f"vise {a.id} not in CNC"
            else:
                bay = w.cnc._first_bay_with_vise()
                assert bay is not None, "no vise in either CNC bay"
            if bay == "bay1":
                w.arm.fork = w.cnc.bay1
                w.cnc.bay1 = None
            else:
                w.arm.fork = w.cnc.bay2
                w.cnc.bay2 = None
        else:
            raise AssertionError("arm not at station or CNC")

    elif isinstance(a, PlaceVise):
        assert w.arm.idle, "arm is not idle"
        assert w.arm.fork is not None, "fork not holding a vise"
        if w.arm.position is ArmPos.STATION:
            assert w.station is None, "station already has a vise"
            w.station = w.arm.fork
            w.arm.fork = None
        elif w.arm.position is ArmPos.CNC:
            db = w.arm.fork.designated_bay
            if db is not None:
                assert getattr(w.cnc, db) is None, f"{db} already occupied"
                setattr(w.cnc, db, w.arm.fork)
            else:
                bay = w.cnc._first_empty_bay()
                assert bay is not None, "no empty bay in CNC"
                setattr(w.cnc, bay, w.arm.fork)
            w.arm.fork = None
        else:
            raise AssertionError("arm not at station or CNC")

    elif isinstance(a, Process):
        assert not w.cnc.machining, "CNC is already machining"
        assert w.cnc.bays_occupied, "both CNC bays must be occupied"
        advance_parts(w)

    else:
        raise TypeError(f"unknown action {a!r}")

    return w
