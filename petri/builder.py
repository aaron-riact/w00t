"""Flow builder — declarative graph construction with named nodes.

This is the recommended way to author scenarios in Python: name everything,
connect by name, allow cycles, branches, and reuse via small helpers.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .net import NodeLayout, PetriNet, Phase, Place, Transition
from .tokens import ResourceToken, Token


class Flow:
    """Declarative builder for a `PetriNet`."""

    def __init__(self, name: str = "flow") -> None:
        self.net = PetriNet(name=name)

    # ------------------------------------------------------------------- #
    # Nodes                                                                #
    # ------------------------------------------------------------------- #
    def place(
        self,
        id: str,
        *,
        label: Optional[str] = None,
        capacity: Optional[int] = None,
        x: float = 0.0,
        y: float = 0.0,
    ) -> Place:
        p = Place(id=id, label=label or id, capacity=capacity,
                  layout=NodeLayout(x, y))
        self.net.add_place(p)
        return p

    def transition(
        self,
        id: str,
        *,
        label: Optional[str] = None,
        phases: Optional[List[Phase]] = None,
        guard=None,
        output_builder=None,
        x: float = 0.0,
        y: float = 0.0,
        **metadata,
    ) -> Transition:
        kwargs: Dict[str, Any] = {
            "id": id,
            "label": label or id,
            "layout": NodeLayout(x, y),
            "metadata": metadata,
        }
        if phases is not None:
            kwargs["phases"] = list(phases)
        if guard is not None:
            kwargs["guard"] = guard
        if output_builder is not None:
            kwargs["output_builder"] = output_builder
        t = Transition(**kwargs)
        self.net.add_transition(t)
        return t

    # ------------------------------------------------------------------- #
    # Connections                                                          #
    # ------------------------------------------------------------------- #
    def connect(self, src, dst, weight: int = 1):
        s = src.id if hasattr(src, "id") else src
        d = dst.id if hasattr(dst, "id") else dst
        return self.net.connect(s, d, weight=weight)

    def chain(self, *nodes) -> None:
        """Connect nodes in order: a → b → c → …"""
        for a, b in zip(nodes, nodes[1:]):
            self.connect(a, b)

    # ------------------------------------------------------------------- #
    def build(self) -> PetriNet:
        return self.net


# --------------------------------------------------------------------------- #
# Resource pool                                                                #
# --------------------------------------------------------------------------- #

class ResourcePool:
    """Helper for populating a 'free' place with named ResourceTokens."""

    def __init__(self, place: Place, resource_type: str) -> None:
        self.place = place
        self.resource_type = resource_type

    def create(self, ids: List[str]) -> List[ResourceToken]:
        tokens: List[ResourceToken] = []
        for rid in ids:
            tok = ResourceToken(resource_type=self.resource_type, resource_id=rid)
            self.place.add(tok)
            tokens.append(tok)
        return tokens
