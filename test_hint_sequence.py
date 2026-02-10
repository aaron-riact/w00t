"""Debug: Try to follow the hint exactly."""
from asm.generic_state import GenericState
from asm.schema_compiler import create_shop_compiler

# Define the typical action sequence
typical_sequence = [
    ("pick_part", {"actor": "robot", "source": "source_table"}),
    ("open_door", {"actor": "robot", "target": "machine"}),
    ("load_machine", {"actor": "robot", "machine": "machine"}),
    ("close_door", {"actor": "robot", "target": "machine"}),
    ("start_machine", {"actor": "robot", "machine": "machine"}),
    ("machine_finishes", {"machine": "machine"}),
    ("open_door", {"actor": "robot", "target": "machine"}),
    ("unload_machine", {"actor": "robot", "machine": "machine"}),
    ("place_part", {"actor": "robot", "target": "dest_table"}),
]

compiler = create_shop_compiler(action_sequence_hint=typical_sequence)

# Initial state
initial = GenericState.from_dict({
    "robot": {"holding_count": 0, "capacity": 1, "can_act": True, "holding_type": None},
    "source_table": {"parts_unmachined": 2, "parts_machined": 0},
    "dest_table": {"parts_unmachined": 0, "parts_machined": 0, "capacity": 10},
    "machine": {"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
})

print("Testing if hint actions work step by step:")
print("=" * 60)

state = initial
for i, (action_name, bindings) in enumerate(typical_sequence):
    print(f"\n{i+1}. {action_name}({bindings})")
    schema = compiler.schemas[action_name]
    
    try:
        state = schema.func(state, **bindings)
        print(f"   ✓ Success")
        
        # Check invariants
        valid, violations = compiler.invariants.check_all(state)
        if not valid:
            print(f"   ✗ Invariant violations: {violations}")
    except Exception as e:
        print(f"   ✗ Failed: {e}")
        break

print("\n" + "=" * 60)
print(f"Goal check: dest machined = {state.get('dest_table', 'parts_machined', 0)}")
