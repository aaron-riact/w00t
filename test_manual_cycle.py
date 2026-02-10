"""Quick test to see if the full machine cycle works manually."""
from asm.generic_state import GenericState
from asm.generic_actions import (
    pick_part, open_door, load_machine, close_door,
    start_machine, machine_finishes, unload_machine, place_part
)

# Initial state
state = GenericState.from_dict({
    "robot": {"holding_count": 0, "capacity": 1, "can_act": True, "holding_type": None},
    "source_table": {"parts_unmachined": 2, "parts_machined": 0},
    "dest_table": {"parts_unmachined": 0, "parts_machined": 0, "capacity": 10},
    "machine": {"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
})

print("Initial state:")
for k, v in state.to_dict().items():
    print(f"  {k}: {v}")

try:
    print("\n1. Pick part from source")
    state = pick_part(state, actor="robot", source="source_table")
    print(f"   Robot: {state.get('robot', 'holding_count')} parts, type={state.get('robot', 'holding_type')}")
    
    print("\n2. Open machine door")
    state = open_door(state, actor="robot", target="machine")
    print(f"   Door: {state.get('machine', 'door')}")
    
    print("\n3. Load machine")
    state = load_machine(state, actor="robot", machine="machine")
    print(f"   Robot: {state.get('robot', 'holding_count')} parts")
    print(f"   Machine: has_part={state.get('machine', 'has_part')}, part_state={state.get('machine', 'part_state')}")
    
    print("\n4. Close door")
    state = close_door(state, actor="robot", target="machine")
    print(f"   Door: {state.get('machine', 'door')}")
    
    print("\n5. Start machine")
    state = start_machine(state, actor="robot", machine="machine")
    print(f"   Machine state: {state.get('machine', 'machine_state')}")
    
    print("\n6. Machine finishes")
    state = machine_finishes(state, machine="machine")
    print(f"   Machine state: {state.get('machine', 'machine_state')}")
    print(f"   Part state: {state.get('machine', 'part_state')}")
    
    print("\n7. Open door")
    state = open_door(state, actor="robot", target="machine")
    print(f"   Door: {state.get('machine', 'door')}")
    
    print("\n8. Unload machine")
    state = unload_machine(state, actor="robot", machine="machine")
    print(f"   Robot: {state.get('robot', 'holding_count')} parts, type={state.get('robot', 'holding_type')}")
    print(f"   Machine: has_part={state.get('machine', 'has_part')}")
    
    print("\n9. Place on dest")
    state = place_part(state, actor="robot", target="dest_table")
    print(f"   Robot: {state.get('robot', 'holding_count')} parts")
    print(f"   Dest: machined={state.get('dest_table', 'parts_machined')}")
    
    print("\n✓ SUCCESS - Full cycle completed!")
    print("\nFinal state:")
    for k, v in state.to_dict().items():
        print(f"  {k}: {v}")
    
except Exception as e:
    print(f"\n✗ FAILED: {e}")
    import traceback
    traceback.print_exc()
