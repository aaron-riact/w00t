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
    """Base class. `choose` returns one (transition, consumed) pair, or None.

    `peek` says what `choose` would return now, without moving any state a
    choice moves — or None where that cannot be known ahead (random)."""

    def choose(self, enabled: List[EnabledEntry]) -> Optional[Choice]:
        raise NotImplementedError

    def peek(self, enabled: List[EnabledEntry]) -> Optional[Choice]:
        return None

    @staticmethod
    def _flatten(enabled: List[EnabledEntry]) -> List[Choice]:
        return [(t, consumed) for t, bindings in enabled for consumed, _ in bindings]


class FirstAvailable(Scheduler):
    def choose(self, enabled):
        flat = self._flatten(enabled)
        return flat[0] if flat else None

    peek = choose   # nothing to advance


class RandomChoice(Scheduler):
    def __init__(self, seed: Optional[int] = None) -> None:
        self.rng = random.Random(seed)

    def choose(self, enabled):
        flat = self._flatten(enabled)
        return self.rng.choice(flat) if flat else None

    def peek(self, enabled):
        """Known ahead only when one transition is possible — which of its
        bindings the choice takes stays random."""
        if len(enabled) != 1:
            return None
        t, bindings = enabled[0]
        return (t, bindings[0][0])


class RoundRobin(Scheduler):
    """Cycles through enabled transitions — fair across competing transitions."""

    def __init__(self) -> None:
        self._cursor = 0

    def peek(self, enabled):
        if not enabled:
            return None
        t, bindings = enabled[self._cursor % len(enabled)]
        return (t, bindings[0][0])

    def choose(self, enabled):
        choice = self.peek(enabled)
        if choice is not None:
            self._cursor = (self._cursor + 1) % len(enabled)
        return choice
