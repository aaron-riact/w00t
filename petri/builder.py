"""Flow builder — declarative graph construction with a small, ergonomic API.

Designed so authoring a scenario in Python reads like the YAML scenarios.
"""
from __future__ import annotations

from typing import Iterable, List, Mapping, Optional, Sequence, Union

from .net import (
    InputArc, NodeLayout, OutputArc, Pack, PetriNet, Phase, Place, Ref,
    Transition,
)
from .tokens import ResourceToken, Token


class Flow:
    """Declarative builder for a `PetriNet`."""

    def __init__(self, name: str = "flow", description: str = "") -> None:
        self.net = PetriNet(name=name, description=description)

    # ------------------------------------------------------------------ #
    def place(
        self,
        id: str,
        *,
        label: Optional[str] = None,
        capacity: Optional[int] = None,
        x: float = 0.0,
        y: float = 0.0,
        resource_pool: Optional[str] = None,
    ) -> Place:
        return self.net.add_place(Place(
            id=id, label=label or id, capacity=capacity,
            layout=NodeLayout(x, y), resource_pool=resource_pool,
        ))

    def transition(
        self,
        id: str,
        *,
        label: Optional[str] = None,
        consume: Sequence[InputArc] = (),
        produce: Sequence[OutputArc] = (),
        static_phases: Optional[Sequence[Phase]] = None,
        guard=None,
        condition: str = "",
        x: float = 0.0,
        y: float = 0.0,
        **metadata,
    ) -> Transition:
        kwargs = dict(
            id=id,
            label=label or id,
            consume=list(consume),
            produce=list(produce),
            static_phases=(
                tuple(static_phases) if static_phases is not None else ()
            ),            layout=NodeLayout(x, y),
            condition=condition,
            metadata=dict(metadata),
        )
        if guard is not None:
            kwargs["guard"] = guard
        return self.net.add_transition(Transition(**kwargs))

    def build(self) -> PetriNet:
        return self.net


# --------------------------------------------------------------------------- #
# Sugar — used by hand-authored scenarios and the YAML loader                #
# --------------------------------------------------------------------------- #

def consume(place: str, bind: str, *, unpack: Iterable[str] = ()) -> InputArc:
    return InputArc(place=place, bind=bind, unpack={r: r for r in unpack})


def emit(place: str, ref: str, *, is_return: bool = False) -> OutputArc:
    return OutputArc(place=place, expr=Ref(ref), is_return=is_return)


def emit_pack(
    place: str, roles: Iterable[str], *,
    kind: str = "composite", is_return: bool = False,
) -> OutputArc:
    return OutputArc(
        place=place, expr=Pack(roles={r: r for r in roles}, kind=kind),
        is_return=is_return,
    )


# --------------------------------------------------------------------------- #
# Resource pool helper                                                        #
# --------------------------------------------------------------------------- #

class ResourcePool:
    """Helper for populating a 'free' place with named ResourceTokens."""

    def __init__(self, place: Place, resource_type: str) -> None:
        self.place = place
        self.resource_type = resource_type
        if place.resource_pool is None:
            place.resource_pool = resource_type

    def create(self, ids: Iterable[str]) -> List[ResourceToken]:
        toks: List[ResourceToken] = []
        for rid in ids:
            tok = ResourceToken(resource_type=self.resource_type, resource_id=rid)
            self.place.add(tok)
            toks.append(tok)
        return toks
