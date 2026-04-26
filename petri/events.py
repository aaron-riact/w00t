"""Append-only event log.

Every state change in the engine is recorded as an Event. The log is the
source of truth — you can replay any prefix to reconstruct state, which
powers the UI scrubber and deterministic debugging.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Event:
    """A single thing that happened. `seq` is assigned by the log."""
    type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    seq: int = -1
    t: float = 0.0          # engine tick when recorded

    def to_dict(self) -> Dict[str, Any]:
        return {"seq": self.seq, "t": self.t, "type": self.type, "payload": self.payload}


class EventLog:
    """Append-only list with deterministic seq numbers."""

    def __init__(self) -> None:
        self._events: List[Event] = []

    def append(self, event: Event) -> Event:
        event.seq = len(self._events)
        self._events.append(event)
        return event

    def __len__(self) -> int:
        return len(self._events)

    def __iter__(self):
        return iter(self._events)

    def __getitem__(self, idx) -> Event:
        return self._events[idx]

    def slice(self, start: int = 0, end: Optional[int] = None) -> List[Event]:
        return list(self._events[start:end])

    def to_list(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._events]
