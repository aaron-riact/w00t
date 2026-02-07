"""Generic state representation using dictionaries for flexibility.

This replaces the fixed AbstractState dataclass with a more flexible
approach that can handle:
- Named entities with arbitrary properties
- Quantities (counts of items by status)
- Dynamic entity types (robot arms, machines, tables, etc.)
"""
from dataclasses import dataclass, field
from typing import Dict, Any, FrozenSet, Tuple
import json


def _freeze(obj: Any) -> Any:
    """Recursively convert mutable structures to immutable for hashing."""
    if isinstance(obj, dict):
        return frozenset((k, _freeze(v)) for k, v in sorted(obj.items()))
    elif isinstance(obj, (list, tuple)):
        return tuple(_freeze(x) for x in obj)
    elif isinstance(obj, set):
        return frozenset(_freeze(x) for x in obj)
    return obj


def _unfreeze(obj: Any) -> Any:
    """Convert frozen structures back to mutable."""
    if isinstance(obj, frozenset):
        # Check if it's a dict-like frozenset (tuples of key-value)
        try:
            items = list(obj)
            if items and all(isinstance(x, tuple) and len(x) == 2 for x in items):
                return {k: _unfreeze(v) for k, v in items}
        except:
            pass
        return set(_unfreeze(x) for x in obj)
    elif isinstance(obj, tuple):
        return [_unfreeze(x) for x in obj]
    return obj


@dataclass(frozen=True)
class GenericState:
    """A generic, hashable state representation.
    
    State is stored as a frozen dict-of-dicts structure:
    {
        "entity_name": {
            "property": value,
            ...
        },
        ...
    }
    
    For quantities, use properties like:
    {
        "source_table": {
            "parts_unmachined": 3,
            "parts_machined": 0,
        }
    }
    """
    _data: FrozenSet[Tuple[str, FrozenSet]] = field(default_factory=frozenset)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Dict[str, Any]]) -> "GenericState":
        """Create a GenericState from a nested dict."""
        frozen = _freeze(data)
        return cls(_data=frozen)
    
    def to_dict(self) -> Dict[str, Dict[str, Any]]:
        """Convert back to a nested dict."""
        return _unfreeze(self._data)
    
    def get(self, entity: str, prop: str, default: Any = None) -> Any:
        """Get a property value for an entity."""
        data = self.to_dict()
        return data.get(entity, {}).get(prop, default)
    
    def set(self, entity: str, prop: str, value: Any) -> "GenericState":
        """Return a new state with the property updated."""
        data = self.to_dict()
        if entity not in data:
            data[entity] = {}
        data[entity][prop] = value
        return GenericState.from_dict(data)
    
    def update(self, updates: Dict[str, Dict[str, Any]]) -> "GenericState":
        """Return a new state with multiple updates applied."""
        data = self.to_dict()
        for entity, props in updates.items():
            if entity not in data:
                data[entity] = {}
            data[entity].update(props)
        return GenericState.from_dict(data)
    
    def entities(self) -> Dict[str, Dict[str, Any]]:
        """Get all entities and their properties."""
        return self.to_dict()
    
    def __repr__(self) -> str:
        data = self.to_dict()
        # Compact representation
        parts = []
        for entity, props in sorted(data.items()):
            prop_str = ", ".join(f"{k}={v}" for k, v in sorted(props.items()))
            parts.append(f"{entity}({prop_str})")
        return "State[" + "; ".join(parts) + "]"


def create_initial_state(**entities: Dict[str, Any]) -> GenericState:
    """Helper to create an initial state from keyword arguments.
    
    Usage:
        state = create_initial_state(
            robot={"holding": None, "capacity": 1},
            source_table={"parts_unmachined": 3, "parts_machined": 0},
        )
    """
    return GenericState.from_dict(entities)
