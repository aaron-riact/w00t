"""Token value types — immutable, composable.

A token is a piece of evidence of presence in a `Place`. Three flavours:

  * Plain `Token`               an unstructured datum (e.g. a part).
  * `ResourceToken`             carries identity (type + id) — robots, CNCs, …
  * Composite (any token whose `parts` dict is non-empty) carries other tokens
    *inside*. This is how we express "the part is currently held by the robot
    together with the CNC slot it has reserved" without inventing a separate
    locking mechanism. The composite simply rides through the net as one
    indivisible token; on the producing side it is unpacked into its parts.

Tokens are deliberately frozen so the engine can rely on identity stability
during binding and history snapshots.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Dict, Mapping
import uuid


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def _empty_parts() -> Mapping[str, "Token"]:
    return MappingProxyType({})


@dataclass(frozen=True)
class Token:
    """Immutable token. `data` carries domain payload (label, process, …).

    Composite tokens use `parts` (role → sub-token). A token is composite
    iff `parts` is non-empty.
    """
    id: str = field(default_factory=_new_id)
    kind: str = "token"
    data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    parts: Mapping[str, "Token"] = field(default_factory=_empty_parts)
    age: int = 0

    @property
    def is_composite(self) -> bool:
        return bool(self.parts)

    def aged_by(self, n: int = 1) -> "Token":
        """Return a copy with `age` advanced by `n` ticks.

        Aging applies only to the outer token: composite parts keep their
        own age — they are independent witnesses of presence.
        """
        return replace(self, age=self.age + n)

    def at_age_zero(self) -> "Token":
        """Return a copy whose age is reset to 0 (used on entry to a place)."""
        return self if self.age == 0 else replace(self, age=0)

    def label(self) -> str:
        if "label" in self.data:
            return str(self.data["label"])
        return self.kind

    def with_data(self, **updates: Any) -> "Token":
        merged: Dict[str, Any] = dict(self.data)
        merged.update(updates)
        return replace(self, data=MappingProxyType(merged))

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "data": dict(self.data),
            "age": self.age,
        }
        if self.parts:
            d["parts"] = {k: v.to_dict() for k, v in self.parts.items()}
        return d


@dataclass(frozen=True)
class ResourceToken(Token):
    """A token that names a specific resource instance.

    `resource_type` is the role (robot, cnc, washer); `resource_id` the
    individual identity.
    """
    resource_type: str = ""
    resource_id: str = ""

    def __post_init__(self) -> None:
        if self.kind == "token" and self.resource_type:
            object.__setattr__(self, "kind", f"resource:{self.resource_type}")

    def label(self) -> str:
        return self.resource_id or self.resource_type or super().label()

    def to_dict(self) -> Dict[str, Any]:
        d = super().to_dict()
        d["resource_type"] = self.resource_type
        d["resource_id"] = self.resource_id
        return d


def pack(role_to_token: Mapping[str, Token], *, kind: str = "composite",
         data: Mapping[str, Any] | None = None) -> Token:
    """Build a composite token from a role→token mapping."""
    return Token(
        kind=kind,
        data=MappingProxyType(dict(data or {})),
        parts=MappingProxyType(dict(role_to_token)),
    )
