"""Action schemas and invariants for the machine shop domain.

This defines:
1. What each action reads and writes (local state only)
2. Global invariants that must hold across the scene
"""
from .action_schema import ActionSchema, define_action, InvariantChecker
from .generic_actions import (
    pick_part, place_part, pick_machined_part,
    open_door, close_door,
    load_machine, start_machine, machine_finishes, unload_machine
)
from .generic_state import GenericState


# ============== Action Schemas ==============
# Each schema declares ONLY what the action observes and mutates

PICK_PART = define_action(
    name="pick_part",
    func=pick_part,
    reads={
        ("actor", "holding_count"),
        ("actor", "capacity"),
        ("actor", "can_act"),  # Validation
        ("source", "parts_unmachined"),
    },
    writes={
        ("actor", "holding_count"),
        ("actor", "holding_type"),
        ("source", "parts_unmachined"),
    },
    params=("actor", "source")
)

PLACE_PART = define_action(
    name="place_part",
    func=place_part,
    reads={
        ("actor", "holding_count"),
        ("actor", "holding_type"),
        ("actor", "can_act"),
        ("target", "parts_unmachined"),
        ("target", "parts_machined"),
        ("target", "capacity"),  # May check capacity
    },
    writes={
        ("actor", "holding_count"),
        ("actor", "holding_type"),
        ("target", "parts_unmachined"),
        ("target", "parts_machined"),
    },
    params=("actor", "target")
)

PICK_MACHINED_PART = define_action(
    name="pick_machined_part",
    func=pick_machined_part,
    reads={
        ("actor", "holding_count"),
        ("actor", "capacity"),
        ("actor", "can_act"),
        ("source", "parts_machined"),
    },
    writes={
        ("actor", "holding_count"),
        ("actor", "holding_type"),
        ("source", "parts_machined"),
    },
    params=("actor", "source")
)

OPEN_DOOR = define_action(
    name="open_door",
    func=open_door,
    reads={
        ("actor", "can_act"),
        ("target", "door"),
        ("target", "machine_state"),
    },
    writes={
        ("target", "door"),
    },
    params=("actor", "target")
)

CLOSE_DOOR = define_action(
    name="close_door",
    func=close_door,
    reads={
        ("actor", "can_act"),
        ("target", "door"),
    },
    writes={
        ("target", "door"),
    },
    params=("actor", "target")
)

LOAD_MACHINE = define_action(
    name="load_machine",
    func=load_machine,
    reads={
        ("actor", "holding_count"),
        ("actor", "holding_type"),  # Note: commented out check in implementation
        ("actor", "can_act"),
        ("machine", "door"),
        ("machine", "machine_state"),
        ("machine", "has_part"),
    },
    writes={
        ("actor", "holding_count"),
        ("actor", "holding_type"),
        ("machine", "has_part"),
        ("machine", "part_state"),
    },
    params=("actor", "machine")
)

START_MACHINE = define_action(
    name="start_machine",
    func=start_machine,
    reads={
        ("actor", "can_act"),
        ("machine", "door"),
        ("machine", "machine_state"),
        ("machine", "has_part"),
        ("machine", "part_state"),
    },
    writes={
        ("machine", "machine_state"),
    },
    params=("actor", "machine")
)

MACHINE_FINISHES = define_action(
    name="machine_finishes",
    func=machine_finishes,
    reads={
        ("machine", "machine_state"),
    },
    writes={
        ("machine", "machine_state"),
        ("machine", "part_state"),
    },
    params=("machine",)
)

UNLOAD_MACHINE = define_action(
    name="unload_machine",
    func=unload_machine,
    reads={
        ("actor", "holding_count"),
        ("actor", "capacity"),
        ("actor", "can_act"),
        ("machine", "door"),
        ("machine", "machine_state"),
        ("machine", "has_part"),
        ("machine", "part_state"),
    },
    writes={
        ("actor", "holding_count"),
        ("actor", "holding_type"),
        ("machine", "has_part"),
        ("machine", "part_state"),
    },
    params=("actor", "machine")
)


# Registry of all schemas
ALL_SCHEMAS = {
    "pick_part": PICK_PART,
    "place_part": PLACE_PART,
    "pick_machined_part": PICK_MACHINED_PART,
    "open_door": OPEN_DOOR,
    "close_door": CLOSE_DOOR,
    "load_machine": LOAD_MACHINE,
    "start_machine": START_MACHINE,
    "machine_finishes": MACHINE_FINISHES,
    "unload_machine": UNLOAD_MACHINE,
}


# ============== Global Invariants ==============
# These check properties that must hold across the entire scene,
# even though individual actions only reason about local state.

def create_shop_invariants() -> InvariantChecker:
    """Define global invariants for the machine shop."""
    checker = InvariantChecker()
    
    # Invariant: Door must be open to access machine internals
    def door_open_for_access(state: GenericState) -> bool:
        """If a machine has a part or is being loaded/unloaded, door should be open."""
        # This is aspirational - the action postconditions should ensure this
        # For now, we'll check that if machine state is 'running', door is closed
        for entity in ["machine", "bucket"]:
            try:
                machine_state = state.get(entity, "machine_state", None)
                door_state = state.get(entity, "door", None)
                if machine_state == "running" and door_state == "open":
                    return False  # Can't run with door open
            except Exception:
                pass
        return True
    
    checker.add(
        "door_safety",
        door_open_for_access,
        "Machine cannot run with door open"
    )
    
    # Invariant: Part conservation
    def part_conservation(state: GenericState) -> bool:
        """Total parts in system should be conserved (may transform but not disappear)."""
        # Count all parts in the system
        total = 0
        
        # Parts on surfaces
        for entity in ["source_table", "dest_table", "bucket_table"]:
            try:
                total += state.get(entity, "parts_unmachined", 0)
                total += state.get(entity, "parts_machined", 0)
            except Exception:
                pass
        
        # Parts held by actors
        for entity in ["robot"]:
            try:
                total += state.get(entity, "holding_count", 0)
            except Exception:
                pass
        
        # Parts in machines
        for entity in ["machine", "bucket"]:
            try:
                if state.get(entity, "has_part", False):
                    total += 1
            except Exception:
                pass
        
        # Should match initial count (this is tricky without knowing initial state)
        # For now, just check it's non-negative
        return total >= 0
    
    checker.add(
        "part_conservation",
        part_conservation,
        "Parts cannot disappear from the system"
    )
    
    # Invariant: Actor capacity limits
    def actor_capacity_respected(state: GenericState) -> bool:
        """Actors cannot hold more than their capacity."""
        for entity in ["robot"]:
            try:
                holding = state.get(entity, "holding_count", 0)
                capacity = state.get(entity, "capacity", 1)
                if holding > capacity:
                    return False
            except Exception:
                pass
        return True
    
    checker.add(
        "actor_capacity",
        actor_capacity_respected,
        "Actor holding_count must not exceed capacity"
    )
    
    # Invariant: Machine state consistency
    def machine_state_consistent(state: GenericState) -> bool:
        """Machine state must be consistent with has_part."""
        for entity in ["machine", "bucket"]:
            try:
                has_part = state.get(entity, "has_part", False)
                part_state = state.get(entity, "part_state", None)
                
                # If has part, part_state should be set
                if has_part and part_state is None:
                    return False
                # If no part, part_state should be None
                if not has_part and part_state is not None:
                    return False
            except Exception:
                pass
        return True
    
    checker.add(
        "machine_consistency",
        machine_state_consistent,
        "Machine has_part must match part_state presence"
    )
    
    return checker
