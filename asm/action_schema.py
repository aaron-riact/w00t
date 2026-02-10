"""Action schemas with read/write sets for local state reasoning.

Instead of a single global state, actions only observe and mutate
the state they care about:
- read_set: predicates the action depends on
- write_set: predicates the action changes

This enables:
- Smaller state space (irrelevant facts don't matter)
- Better guard inference (only mention what's actually read)
- Natural parallelism (non-overlapping read/write sets can run in parallel)
- Global consistency (invariants checked after actions)
"""
from dataclasses import dataclass, field
from typing import Callable, Set, Tuple, Dict, Any, Optional, FrozenSet
from .generic_state import GenericState


# Predicate = (entity, key) tuple
# Example: ("robot", "holding_count"), ("source_table", "parts_unmachined")
Predicate = Tuple[str, str]


@dataclass(frozen=True)
class ActionSchema:
    """Schema defining what an action reads and writes.
    
    The read/write sets are defined in terms of predicates:
    - Each predicate is (entity, key) identifying a specific fact
    - Actions only care about facts in their read/write sets
    - Facts outside these sets are invisible to the action
    """
    name: str
    func: Callable
    # Predicates this action depends on (observes)
    reads: FrozenSet[Predicate] = field(default_factory=frozenset)
    # Predicates this action changes (mutates)
    writes: FrozenSet[Predicate] = field(default_factory=frozenset)
    # Parameters the action takes (beyond state)
    params: Tuple[str, ...] = field(default_factory=tuple)
    
    def __post_init__(self):
        """Ensure writes is a subset of reads (actions write what they read)."""
        # Actually, this isn't always true - an action might write something
        # it doesn't need to read first. Let's not enforce this.
        pass
    
    def get_read_set(self, bindings: Dict[str, str]) -> Set[Predicate]:
        """Get concrete predicates this action reads given parameter bindings.
        
        Args:
            bindings: Maps parameter names to entity names
                     e.g., {"actor": "robot", "source": "source_table"}
        
        Returns:
            Set of concrete predicates like {("robot", "holding_count"), ...}
        """
        result = set()
        for entity_param, key in self.reads:
            if entity_param in bindings:
                entity = bindings[entity_param]
                result.add((entity, key))
            else:
                # Literal entity name, not a parameter
                result.add((entity_param, key))
        return result
    
    def get_write_set(self, bindings: Dict[str, str]) -> Set[Predicate]:
        """Get concrete predicates this action writes given parameter bindings."""
        result = set()
        for entity_param, key in self.writes:
            if entity_param in bindings:
                entity = bindings[entity_param]
                result.add((entity, key))
            else:
                result.add((entity_param, key))
        return result
    
    def conflicts_with(self, other: 'ActionSchema', 
                      self_bindings: Dict[str, str],
                      other_bindings: Dict[str, str]) -> bool:
        """Check if this action conflicts with another (cannot run in parallel).
        
        Two actions conflict if:
        - One writes what the other reads
        - Both write the same predicate
        
        If they don't conflict, they can potentially run in parallel.
        """
        self_reads = self.get_read_set(self_bindings)
        self_writes = self.get_write_set(self_bindings)
        other_reads = other.get_read_set(other_bindings)
        other_writes = other.get_write_set(other_bindings)
        
        # Write/read conflicts
        if self_writes & other_reads:
            return True
        if other_writes & self_reads:
            return True
        # Write/write conflicts
        if self_writes & other_writes:
            return True
        
        return False
    
    def independent_of(self, other: 'ActionSchema',
                      self_bindings: Dict[str, str],
                      other_bindings: Dict[str, str]) -> bool:
        """Check if this action is independent of another (can run in parallel)."""
        return not self.conflicts_with(other, self_bindings, other_bindings)


def define_action(name: str, 
                  func: Callable,
                  reads: Set[Predicate],
                  writes: Set[Predicate],
                  params: Tuple[str, ...] = ()) -> ActionSchema:
    """Helper to define an action schema.
    
    Args:
        name: Action name
        func: Implementation function
        reads: Set of (entity_param, key) predicates the action reads
        writes: Set of (entity_param, key) predicates the action writes
        params: Tuple of parameter names the action takes
    
    Example:
        define_action(
            "pick_part",
            pick_part,
            reads={("actor", "holding_count"), ("actor", "capacity"), 
                   ("source", "parts_unmachined")},
            writes={("actor", "holding_count"), ("actor", "holding_type"),
                    ("source", "parts_unmachined")},
            params=("actor", "source")
        )
    """
    return ActionSchema(
        name=name,
        func=func,
        reads=frozenset(reads),
        writes=frozenset(writes),
        params=params
    )


# ============== Invariant System ==============

@dataclass
class Invariant:
    """A global invariant that must hold after any sequence of actions.
    
    Invariants validate global consistency even though actions only
    reason about local state.
    """
    name: str
    check: Callable[[GenericState], bool]
    description: str = ""
    
    def validate(self, state: GenericState) -> bool:
        """Check if the invariant holds in the given state."""
        try:
            return self.check(state)
        except Exception:
            return False
    
    def explain_violation(self, state: GenericState) -> Optional[str]:
        """If invariant is violated, explain why."""
        if self.validate(state):
            return None
        return f"Invariant '{self.name}' violated: {self.description}"


class InvariantChecker:
    """Validates global invariants after action sequences."""
    
    def __init__(self):
        self.invariants: list[Invariant] = []
    
    def add_invariant(self, invariant: Invariant):
        """Register a new invariant."""
        self.invariants.append(invariant)
    
    def add(self, name: str, check: Callable[[GenericState], bool], 
            description: str = ""):
        """Convenience method to add an invariant."""
        self.add_invariant(Invariant(name, check, description))
    
    def check_all(self, state: GenericState) -> Tuple[bool, list[str]]:
        """Check all invariants, return (success, violations).
        
        Returns:
            (True, []) if all pass
            (False, ["violation 1", ...]) if any fail
        """
        violations = []
        for inv in self.invariants:
            if not inv.validate(state):
                reason = inv.explain_violation(state)
                if reason:
                    violations.append(reason)
        
        return len(violations) == 0, violations
    
    def validate(self, state: GenericState) -> bool:
        """Return True if all invariants hold."""
        return self.check_all(state)[0]
