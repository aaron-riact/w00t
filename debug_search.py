"""Debug the search to see why it stops at depth 5."""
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

initial = GenericState.from_dict({
    "robot": {"holding_count": 0, "capacity": 1, "can_act": True, "holding_type": None},
    "source_table": {"parts_unmachined": 2, "parts_machined": 0},
    "dest_table": {"parts_unmachined": 0, "parts_machined": 0, "capacity": 10},
    "machine": {"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
})

def goal(state: GenericState) -> bool:
    return state.get("dest_table", "parts_machined", 0) >= 1

entities = {
    "actor": ["robot"],
    "source": ["source_table", "dest_table"],
    "target": ["dest_table", "source_table", "machine"],
    "machine": ["machine"],
}

print("Entities available:")
for k, v in entities.items():
    print(f"  {k}: {v}")

print(f"\nHint has {len(typical_sequence)} actions")
print("\nTesting binding generation for first 3 actions:")
for i in range(min(3, len(typical_sequence))):
    action_name, expected_bindings = typical_sequence[i]
    schema = compiler.schemas[action_name]
    generated = compiler._generate_bindings(schema, entities)
    print(f"\n{i+1}. {action_name}")
    print(f"   Expected: {expected_bindings}")
    print(f"   Generated {len(generated)} bindings:")
    for b in generated[:5]:  # Show first 5
        print(f"      {b}")
    if len(generated) > 5:
        print(f"      ... and {len(generated) - 5} more")
    
    # Check if expected is in generated
    if expected_bindings in generated:
        print(f"   ✓ Expected bindings are included")
    else:
        print(f"   ✗ WARNING: Expected bindings NOT in generated set!")

print("\n" + "=" * 60)
print("Running search...")
diag = compiler.find_repair_paths(initial, goal, entities, max_depth=20, max_paths=1)
print(f"Searched: {diag.searched_states} states")
print(f"Max depth: {diag.max_depth_reached}")
print(f"Success: {diag.success}")
if diag.paths:
    print(f"\nFound path:")
    print(diag.paths[0])
