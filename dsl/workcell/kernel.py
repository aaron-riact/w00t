"""Core types of the embedded workcell DSL.

Flows are plain data structures built from these types and interpreted by
sim.Sim. No parser: this *is* the DSL for now (see PLAN.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field


# --- the cell: places, locks, parts -------------------------------------

@dataclass
class Place:
    name: str
    cap: int
    parkable: bool = True  # M1: static flag; pose-conditional guards later
    sensed: bool = False   # True = part presence is re-readable at boot


@dataclass
class Lock:
    name: str


@dataclass
class Part:
    """A colored token with identity.

    cap > 0 makes it a *carrier*: a mobile place (vice, pallet, AMR deck).
    Other parts can sit in it (their `place` is the carrier's id), and they
    ride along implicitly when the carrier moves."""
    id: str
    type: str
    place: str | None  # None = consumed by a rewrite
    claimed_by: object = None  # FlowRun | None
    cap: int = 0


@dataclass
class Cell:
    places: dict[str, Place]
    locks: dict[str, Lock]
    parts: list[Part]

    def parts_at(self, place: str) -> list[Part]:
        return [p for p in self.parts if p.place == place]


# --- claims (what a Reserve acquires, atomically) ------------------------

@dataclass
class LockClaim:
    lock: str


@dataclass
class TokenClaim:
    """Claim some part of `part_type` currently in `place`; bind it to `bind`.

    with_berth=True also leases the spot the token currently occupies
    (bound as `{bind}.berth`), so a take-out-and-put-back cycle keeps the
    return slot reserved — the standing analog of holding a lease across a
    flip."""
    bind: str
    part_type: str
    place: str
    with_berth: bool = False


@dataclass
class SlotClaim:
    """Claim one unit of free capacity in any of `places` — or, with
    `carrier`, inside the carrier part bound to that name. Binds the chosen
    slot (as a HeldSlot) to `bind`."""
    bind: str
    places: tuple[str, ...] = ()
    carrier: str | None = None


@dataclass
class HeldSlot:
    """A slot claim after acquisition: a lease on one unit of capacity.
    A Move in fills it; a Move out empties it but the lease stays held —
    that is what keeps a claim scope open across re-visits (the flip case).
    It frees only on explicit Release or at flow end."""
    bind: str
    place: str
    occupant: object = None  # Part | None
    released: bool = False


# --- steps ----------------------------------------------------------------

@dataclass
class Prim:
    """Leaf action mapped to a (mock) device command."""
    name: str
    dur: float
    note: str = ""
    needs: tuple[str, ...] = ()
    emits: str | None = None  # event emitted when the prim completes ("!name")

    @property
    def label(self) -> str:
        return f"{self.name}[{self.note}]" if self.note else self.name


@dataclass
class Move:
    """The net transition: relocate a part. `dst` must name a held, empty
    slot lease — a part never leaves a place without a claimed
    destination."""
    part: str  # ctx binding of a Part
    src: str   # ctx binding (HeldSlot) or literal place name
    dst: str   # ctx binding of a HeldSlot


@dataclass
class Rewrite:
    """Consume one part, produce others. Each output is
    (bind, part_type, dst): dst is a slot-claim binding, or None meaning
    'in place of the consumed part' (reuses its slot)."""
    consume: str
    outputs: list[tuple[str, str, str | None]]


@dataclass
class Emit:
    name: str


@dataclass
class AwaitEvent:
    name: str


@dataclass
class Seq:
    steps: list


@dataclass
class Par:
    branches: list


@dataclass
class Task:
    """Reusable block; atomic at call sites, arbitrary seq/par inside.
    Events (Emit/AwaitEvent/prim emits) are scoped to the enclosing Task."""
    name: str
    body: list


@dataclass
class Reserve:
    claims: list


@dataclass
class Release:
    """Release locks and/or slot leases (by lock name / claim binding)."""
    names: list[str]


@dataclass
class Flow:
    name: str
    steps: list = field(default_factory=list)
