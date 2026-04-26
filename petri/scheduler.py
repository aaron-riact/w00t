"""Auto-fire schedulers.

A `Scheduler` picks one (transition, binding) pair from the enabled set.
Strategies are deliberately tiny — composition is handled at call sites.
"""
from __future__ import annotations

import random
from typing import List, Optional, Tuple

from .net import Transition
from .tokens import Token


Choice = Tuple[Transition, List[Token]]


class Scheduler:
    """Base class. `choose` returns one binding to fire, or None for idle."""

    def choose(self, enabled: List[Tuple[Transition, List[List[Token]]]]) -> Optional[Choice]:
        raise NotImplementedError

    @staticmethod
    def _flatten(enabled):
        out = []
        for t, bindings in enabled:
            for b in bindings:
                out.append((t, b))
        return out


class FirstAvailable(Scheduler):
    def choose(self, enabled):
        flat = self._flatten(enabled)
        return flat[0] if flat else None


class RandomChoice(Scheduler):
    def __init__(self, seed: Optional[int] = None) -> None:
        self.rng = random.Random(seed)

    def choose(self, enabled):
        flat = self._flatten(enabled)
        return self.rng.choice(flat) if flat else None


class RoundRobin(Scheduler):
    """Cycles through enabled transition ids — fair across competing transitions."""

    def __init__(self) -> None:
        self._cursor = 0

    def choose(self, enabled):
        if not enabled:
            return None
        ids = [t.id for t, _ in enabled]
        self._cursor = self._cursor % len(ids)
        # rotate starting point each call so winners change
        ordered = enabled[self._cursor:] + enabled[: self._cursor]
        self._cursor = (self._cursor + 1) % len(enabled)
        t, bindings = ordered[0]
        return (t, bindings[0])
