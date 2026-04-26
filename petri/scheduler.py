"""Auto-fire schedulers.

A `Scheduler.choose` picks one (transition, consumed-tokens) pair from the
enabled set, or returns None when nothing fires. Strategies are deliberately
tiny; composition is handled at call sites.
"""
from __future__ import annotations

import random
from typing import Dict, List, Optional, Tuple

from .net import Transition
from .tokens import Token


# enabled_transitions emits (transition, [(consumed_tokens, binding_map), …])
EnabledEntry = Tuple[Transition, List[Tuple[List[Token], Dict[str, Token]]]]
Choice = Tuple[Transition, List[Token]]


class Scheduler:
    """Base class. `choose` returns one (transition, consumed) pair, or None."""

    def choose(self, enabled: List[EnabledEntry]) -> Optional[Choice]:
        raise NotImplementedError

    @staticmethod
    def _flatten(enabled: List[EnabledEntry]) -> List[Choice]:
        return [(t, consumed) for t, bindings in enabled for consumed, _ in bindings]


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
    """Cycles through enabled transitions — fair across competing transitions."""

    def __init__(self) -> None:
        self._cursor = 0

    def choose(self, enabled):
        if not enabled:
            return None
        idx = self._cursor % len(enabled)
        self._cursor = (self._cursor + 1) % max(len(enabled), 1)
        t, bindings = enabled[idx]
        consumed, _ = bindings[0]
        return (t, consumed)
