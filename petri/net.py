"""Static Petri net structure: Places, Transitions, Arcs.

Runtime concerns (firing, instances, phases) live in `petri.engine`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .tokens import Token


# --------------------------------------------------------------------------- #
# Layout                                                                      #
# --------------------------------------------------------------------------- #

@dataclass
class NodeLayout:
    x: float = 0.0
    y: float = 0.0


# --------------------------------------------------------------------------- #
# Phases                                                                      #
# --------------------------------------------------------------------------- #

@dataclass
class Phase:
    """A named sub-step of a transition (e.g. APPROACH/CONTACT/RETREAT).

    `duration` is in engine ticks. The phase advances when its tick budget
    is exhausted — keeping motion phases inside one transition (no graph
    explosion) while remaining observable.
    """
    name: str
    duration: int = 1


# --------------------------------------------------------------------------- #
# Places                                                                      #
# --------------------------------------------------------------------------- #

@dataclass
class Place:
    id: str
    label: str = ""
    capacity: Optional[int] = None        # None = unbounded
    tokens: List[Token] = field(default_factory=list)
    layout: NodeLayout = field(default_factory=NodeLayout)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.id

    def add(self, token: Token) -> None:
        if self.capacity is not None and len(self.tokens) >= self.capacity:
            raise OverflowError(f"place '{self.id}' is at capacity {self.capacity}")
        self.tokens.append(token)

    def remove(self, token: Token) -> None:
        self.tokens.remove(token)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "capacity": self.capacity,
            "tokens": [t.to_dict() for t in self.tokens],
            "layout": {"x": self.layout.x, "y": self.layout.y},
        }


# --------------------------------------------------------------------------- #
# Transitions                                                                 #
# --------------------------------------------------------------------------- #

# A guard receives the candidate input tokens (in input-place order) and
# returns True if the binding should be considered enabled.
Guard = Callable[[Sequence[Token]], bool]

# An output spec produces (place_id, Token) tuples to deposit on completion.
# It receives the consumed tokens and the running instance for context.
# Returning an empty list is legal (e.g. sink transitions).
OutputBuilder = Callable[[Sequence[Token], "object"], List[Tuple[str, Token]]]


def _default_guard(_tokens: Sequence[Token]) -> bool:
    return True


@dataclass
class Transition:
    id: str
    label: str = ""
    inputs: List[str] = field(default_factory=list)        # place ids
    outputs: List[str] = field(default_factory=list)       # default deposit places
    guard: Guard = field(default=_default_guard)
    output_builder: Optional[OutputBuilder] = None
    phases: List[Phase] = field(default_factory=list)
    layout: NodeLayout = field(default_factory=NodeLayout)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.id
        if not self.phases:
            self.phases = [Phase("run", duration=1)]

    def total_duration(self) -> int:
        return sum(p.duration for p in self.phases)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "inputs": list(self.inputs),
            "outputs": list(self.outputs),
            "phases": [{"name": p.name, "duration": p.duration} for p in self.phases],
            "layout": {"x": self.layout.x, "y": self.layout.y},
            "metadata": dict(self.metadata),
        }


# --------------------------------------------------------------------------- #
# Arcs (display only — semantics live on Transition.inputs/outputs)           #
# --------------------------------------------------------------------------- #

@dataclass
class Arc:
    src: str
    dst: str
    weight: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {"src": self.src, "dst": self.dst, "weight": self.weight}


# --------------------------------------------------------------------------- #
# Net                                                                         #
# --------------------------------------------------------------------------- #

@dataclass
class PetriNet:
    name: str = "net"
    places: Dict[str, Place] = field(default_factory=dict)
    transitions: Dict[str, Transition] = field(default_factory=dict)
    arcs: List[Arc] = field(default_factory=list)

    # ------------------------------------------------------------------- #
    def add_place(self, place: Place) -> Place:
        if place.id in self.places:
            raise ValueError(f"duplicate place id: {place.id}")
        self.places[place.id] = place
        return place

    def add_transition(self, transition: Transition) -> Transition:
        if transition.id in self.transitions:
            raise ValueError(f"duplicate transition id: {transition.id}")
        self.transitions[transition.id] = transition
        return transition

    def connect(self, src: str, dst: str, weight: int = 1) -> Arc:
        if src in self.places and dst in self.transitions:
            self.transitions[dst].inputs.append(src)
        elif src in self.transitions and dst in self.places:
            self.transitions[src].outputs.append(dst)
        else:
            raise ValueError(
                f"arc must go place→transition or transition→place: {src!r} → {dst!r}"
            )
        arc = Arc(src=src, dst=dst, weight=weight)
        self.arcs.append(arc)
        return arc

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "places": [p.to_dict() for p in self.places.values()],
            "transitions": [t.to_dict() for t in self.transitions.values()],
            "arcs": [a.to_dict() for a in self.arcs],
        }
