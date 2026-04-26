"""Token value types.

A `Token` is the unit of presence in a Place. `ResourceToken` carries
identity (type + id) so resources (robot, CNC, washer) can be modeled
as plain tokens — no separate scheduler, no mutexes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict
import uuid


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass
class Token:
    """Generic token. `data` carries domain payload (e.g. process name)."""
    id: str = field(default_factory=_new_id)
    kind: str = "token"
    data: Dict[str, Any] = field(default_factory=dict)

    def label(self) -> str:
        return self.data.get("label") or self.kind

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "data": dict(self.data)}


@dataclass
class ResourceToken(Token):
    """A token that names a specific resource instance.

    Acquired by transitions that need exclusive use of a resource and
    released back to a free-pool place when the work is done.
    """
    resource_type: str = ""
    resource_id: str = ""

    def __post_init__(self) -> None:
        # Tag kind so UI/debug can recognize resources at a glance.
        if self.kind == "token":
            self.kind = f"resource:{self.resource_type}"

    def label(self) -> str:
        return self.resource_id or self.resource_type or "resource"

    def to_dict(self) -> Dict[str, Any]:
        d = super().to_dict()
        d["resource_type"] = self.resource_type
        d["resource_id"] = self.resource_id
        return d
