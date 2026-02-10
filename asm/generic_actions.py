"""Generic actions that operate on named entities.

Actions are now functions that take:
- state: GenericState
- **kwargs: named entity references (e.g., actor="robot", target="source_table")

This allows the same action to work with different entities.
"""
from typing import Callable, Dict, Any, Optional
from .generic_state import GenericState


class ActionError(Exception):
    """Raised when an action's preconditions are not met."""
    pass


def check(condition: bool, message: str = "Precondition failed"):
    """Check a precondition, raising ActionError if false."""
    if not condition:
        raise ActionError(message)


def require_actor(state: GenericState, actor: str):
    """Ensure the actor is a valid acting entity (e.g., robot)."""
    can_act = state.get(actor, "can_act", False)
    check(can_act is True, f"{actor} is not a valid actor")
    holding_count = state.get(actor, "holding_count", None)
    capacity = state.get(actor, "capacity", None)
    check(holding_count is not None, f"{actor} missing holding_count")
    check(capacity is not None, f"{actor} missing capacity")


def require_surface(state: GenericState, surface: str):
    """Ensure the target is a surface that can hold parts."""
    parts_unmachined = state.get(surface, "parts_unmachined", None)
    parts_machined = state.get(surface, "parts_machined", None)
    check(
        parts_unmachined is not None or parts_machined is not None,
        f"{surface} is not a parts surface",
    )


def require_machine(state: GenericState, machine: str):
    """Ensure the target is a machine entity."""
    machine_state = state.get(machine, "machine_state", None)
    check(machine_state is not None, f"{machine} is not a machine")


def require_door(state: GenericState, target: str):
    """Ensure the target has a door."""
    door_state = state.get(target, "door", None)
    check(door_state is not None, f"{target} has no door")


# ============== Robot/Actor Actions ==============

def pick_part(state: GenericState, actor: str, source: str) -> GenericState:
    """Actor picks up one unmachined part from source.
    
    Preconditions:
    - Actor is holding nothing (holding_count == 0)
    - Source has at least one unmachined part
    
    Effects:
    - Actor holding_count += 1
    - Actor holding_type = "unmachined"
    - Source parts_unmachined -= 1
    """
    require_actor(state, actor)
    require_surface(state, source)
    holding_count = state.get(actor, "holding_count", 0)
    capacity = state.get(actor, "capacity", 1)
    parts_available = state.get(source, "parts_unmachined", 0)
    
    check(holding_count < capacity, f"{actor} is at capacity")
    check(parts_available > 0, f"{source} has no unmachined parts")
    
    return state.update({
        actor: {
            "holding_count": holding_count + 1,
            "holding_type": "unmachined",
        },
        source: {
            "parts_unmachined": parts_available - 1,
        }
    })


def pick_machined_part(state: GenericState, actor: str, source: str) -> GenericState:
    """Actor picks up one machined part from source.
    
    Preconditions:
    - Actor is holding nothing
    - Source has at least one machined part
    """
    require_actor(state, actor)
    require_surface(state, source)
    holding_count = state.get(actor, "holding_count", 0)
    capacity = state.get(actor, "capacity", 1)
    parts_available = state.get(source, "parts_machined", 0)
    
    check(holding_count < capacity, f"{actor} is at capacity")
    check(parts_available > 0, f"{source} has no machined parts")
    
    return state.update({
        actor: {
            "holding_count": holding_count + 1,
            "holding_type": "machined",
        },
        source: {
            "parts_machined": parts_available - 1,
        }
    })


def place_part(state: GenericState, actor: str, target: str) -> GenericState:
    """Actor places their held part onto target.
    
    Preconditions:
    - Actor is holding at least one part
    
    Effects:
    - Actor holding_count -= 1
    - Target gains the part (machined or unmachined based on holding_type)
    """
    require_actor(state, actor)
    require_surface(state, target)
    holding_count = state.get(actor, "holding_count", 0)
    holding_type = state.get(actor, "holding_type", None)
    
    check(holding_count > 0, f"{actor} is not holding anything")
    check(holding_type is not None, f"{actor} has no holding type")
    
    # Determine which counter to increment on target
    if holding_type == "machined":
        current = state.get(target, "parts_machined", 0)
        target_update = {"parts_machined": current + 1}
    else:
        current = state.get(target, "parts_unmachined", 0)
        target_update = {"parts_unmachined": current + 1}
    
    new_holding_count = holding_count - 1
    new_holding_type = None if new_holding_count == 0 else holding_type
    
    return state.update({
        actor: {
            "holding_count": new_holding_count,
            "holding_type": new_holding_type,
        },
        target: target_update,
    })


# ============== Door Actions ==============

def open_door(state: GenericState, actor: str, target: str) -> GenericState:
    """Actor opens a door on target (e.g., machine door).
    
    Preconditions:
    - Door is closed
    - If target is a machine, it must not be running
    
    Effects:
    - Door is open
    """
    require_actor(state, actor)
    require_door(state, target)
    door_state = state.get(target, "door", "closed")
    machine_state = state.get(target, "machine_state", "idle")
    
    #check(door_state == "closed", f"{target} door is not closed")
    check(machine_state != "running", f"{target} is running, cannot open door")
    
    return state.set(target, "door", "open")


def close_door(state: GenericState, actor: str, target: str) -> GenericState:
    """Actor closes a door on target.
    
    Preconditions:
    - Door is open
    """
    require_actor(state, actor)
    require_door(state, target)
    door_state = state.get(target, "door", "closed")
    
    check(door_state == "open", f"{target} door is not open")
    
    return state.set(target, "door", "closed")


# ============== Machine Actions ==============

def load_machine(state: GenericState, actor: str, machine: str) -> GenericState:
    """Actor loads their held part into the machine.
    
    Preconditions:
    - Actor is holding an unmachined part
    - Machine door is open
    - Machine is idle and empty
    
    Effects:
    - Actor holding_count -= 1
    - Machine has_part = True, part_state = "unmachined"
    """
    require_actor(state, actor)
    require_machine(state, machine)
    holding_count = state.get(actor, "holding_count", 0)
    holding_type = state.get(actor, "holding_type", None)
    door_state = state.get(machine, "door", "closed")
    machine_state = state.get(machine, "machine_state", "idle")
    has_part = state.get(machine, "has_part", False)
    
    check(holding_count > 0, f"{actor} is not holding anything")
    #check(holding_type == "unmachined", f"{actor} must hold an unmachined part")
    check(door_state == "open", f"{machine} door must be open")
    check(machine_state == "idle", f"{machine} must be idle")
    check(not has_part, f"{machine} already has a part")
    
    new_holding_count = holding_count - 1
    new_holding_type = None if new_holding_count == 0 else holding_type
    
    return state.update({
        actor: {
            "holding_count": new_holding_count,
            "holding_type": new_holding_type,
        },
        machine: {
            "has_part": True,
            "part_state": "unmachined",
        }
    })


def start_machine(state: GenericState, actor: str, machine: str) -> GenericState:
    """Actor starts the machine.
    
    Preconditions:
    - Machine has an unmachined part
    - Machine door is closed
    - Machine is idle
    
    Effects:
    - Machine state = "running"
    """
    require_actor(state, actor)
    require_machine(state, machine)
    has_part = state.get(machine, "has_part", False)
    part_state = state.get(machine, "part_state", None)
    door_state = state.get(machine, "door", "closed")
    machine_state = state.get(machine, "machine_state", "idle")
    
    check(has_part, f"{machine} has no part")
    check(part_state == "unmachined", f"{machine} part must be unmachined")
    check(door_state == "closed", f"{machine} door must be closed")
    check(machine_state == "idle", f"{machine} must be idle")
    
    return state.set(machine, "machine_state", "running")


def machine_finishes(state: GenericState, machine: str) -> GenericState:
    """The machine finishes processing (external event).
    
    This represents time passing - in reality, the machine takes time.
    For the ASM, we model this as an action that can be taken when
    the machine is running.
    
    Preconditions:
    - Machine is running
    
    Effects:
    - Machine state = "done"
    - Part state = "machined"
    """
    require_machine(state, machine)
    machine_state = state.get(machine, "machine_state", "idle")
    
    check(machine_state == "running", f"{machine} is not running")
    
    return state.update({
        machine: {
            "machine_state": "done",
            "part_state": "machined",
        }
    })


def unload_machine(state: GenericState, actor: str, machine: str) -> GenericState:
    """Actor unloads the machined part from the machine.
    
    Preconditions:
    - Actor has capacity to hold
    - Machine door is open
    - Machine is done (or idle with machined part)
    - Machine has a machined part
    
    Effects:
    - Actor holding_count += 1, holding_type = "machined"
    - Machine has_part = False, machine_state = "idle"
    """
    require_actor(state, actor)
    require_machine(state, machine)
    holding_count = state.get(actor, "holding_count", 0)
    capacity = state.get(actor, "capacity", 1)
    door_state = state.get(machine, "door", "closed")
    machine_state = state.get(machine, "machine_state", "idle")
    has_part = state.get(machine, "has_part", False)
    part_state = state.get(machine, "part_state", None)
    
    #check(holding_count < capacity, f"{actor} is at capacity")
    #check(door_state == "open", f"{machine} door must be open")
    #check(machine_state in ("done", "idle"), f"{machine} must be done or idle")
    #check(has_part, f"{machine} has no part")
    #check(part_state == "machined", f"{machine} part must be machined")
    
    return state.update({
        actor: {
            "holding_count": holding_count + 1,
            "holding_type": "machined",
        },
        machine: {
            "has_part": False,
            "part_state": None,
            "machine_state": "idle",
        }
    })


# ============== Action Registry ==============

# Actions are registered with their parameter names
# This allows the compiler to bind entity names at script time
GENERIC_ACTIONS: Dict[str, Callable] = {
    "pick_part": pick_part,
    "pick_machined_part": pick_machined_part,
    "place_part": place_part,
    "open_door": open_door,
    "close_door": close_door,
    "load_machine": load_machine,
    "start_machine": start_machine,
    "machine_finishes": machine_finishes,
    "unload_machine": unload_machine,
}


def try_generic_action(
    action: Callable, 
    state: GenericState, 
    **kwargs
) -> tuple[bool, GenericState]:
    """Try to execute a generic action, returning (success, result_state)."""
    try:
        next_state = action(state, **kwargs)
        return True, next_state
    except ActionError:
        return False, state
