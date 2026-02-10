"""Demo showing action schemas with read/write sets and parallelism analysis.

This demonstrates:
1. Actions only observe/mutate what they declare (local state)
2. Parallelism detection based on read/write independence
3. Global invariant checking
"""
from asm.generic_state import GenericState
from asm.shop_schemas import (
    ALL_SCHEMAS, PICK_PART, PLACE_PART, OPEN_DOOR, CLOSE_DOOR,
    LOAD_MACHINE, START_MACHINE, UNLOAD_MACHINE,
    create_shop_invariants
)


def demo_read_write_sets():
    """Show what each action reads and writes."""
    print("=" * 70)
    print("ACTION READ/WRITE SETS")
    print("=" * 70)
    
    for name, schema in ALL_SCHEMAS.items():
        print(f"\n{name.upper()}")
        print(f"  Parameters: {schema.params}")
        print(f"  Reads:  {sorted(schema.reads)}")
        print(f"  Writes: {sorted(schema.writes)}")
    
    print("\n" + "=" * 70)


def demo_parallelism_detection():
    """Analyze which actions can run in parallel."""
    print("\n" + "=" * 70)
    print("PARALLELISM ANALYSIS")
    print("=" * 70)
    
    # Example scenario: robot1 on source_table, robot2 on dest_table
    scenarios = [
        {
            "name": "Two robots picking from different tables",
            "action1": ("pick_part", {"actor": "robot1", "source": "source_table"}),
            "action2": ("pick_part", {"actor": "robot2", "source": "dest_table"}),
        },
        {
            "name": "Same robot picking and placing (impossible anyway)",
            "action1": ("pick_part", {"actor": "robot", "source": "source_table"}),
            "action2": ("place_part", {"actor": "robot", "target": "dest_table"}),
        },
        {
            "name": "Robot picking while machine runs",
            "action1": ("pick_part", {"actor": "robot", "source": "source_table"}),
            "action2": ("start_machine", {"actor": "robot2", "machine": "machine"}),
        },
        {
            "name": "Robot operating two different machines",
            "action1": ("load_machine", {"actor": "robot", "machine": "machine1"}),
            "action2": ("unload_machine", {"actor": "robot", "machine": "machine2"}),
        },
        {
            "name": "Two robots, different doors",
            "action1": ("open_door", {"actor": "robot1", "target": "machine"}),
            "action2": ("close_door", {"actor": "robot2", "target": "bucket"}),
        },
        {
            "name": "Same robot, same machine (conflict)",
            "action1": ("load_machine", {"actor": "robot", "machine": "machine"}),
            "action2": ("start_machine", {"actor": "robot", "machine": "machine"}),
        },
    ]
    
    for scenario in scenarios:
        name = scenario["name"]
        action1_name, bindings1 = scenario["action1"]
        action2_name, bindings2 = scenario["action2"]
        
        schema1 = ALL_SCHEMAS[action1_name]
        schema2 = ALL_SCHEMAS[action2_name]
        
        reads1 = schema1.get_read_set(bindings1)
        writes1 = schema1.get_write_set(bindings1)
        reads2 = schema2.get_read_set(bindings2)
        writes2 = schema2.get_write_set(bindings2)
        
        independent = schema1.independent_of(schema2, bindings1, bindings2)
        
        print(f"\n{name}")
        print(f"  Action 1: {action1_name}{bindings1}")
        print(f"    Reads:  {sorted(reads1)}")
        print(f"    Writes: {sorted(writes1)}")
        print(f"  Action 2: {action2_name}{bindings2}")
        print(f"    Reads:  {sorted(reads2)}")
        print(f"    Writes: {sorted(writes2)}")
        
        if independent:
            print(f"  ✓ INDEPENDENT - Can run in parallel")
        else:
            # Show conflicts
            conflicts = []
            if writes1 & reads2:
                conflicts.append(f"A1 writes, A2 reads: {sorted(writes1 & reads2)}")
            if writes2 & reads1:
                conflicts.append(f"A2 writes, A1 reads: {sorted(writes2 & reads1)}")
            if writes1 & writes2:
                conflicts.append(f"Both write: {sorted(writes1 & writes2)}")
            
            print(f"  ✗ CONFLICT - Cannot run in parallel")
            for conflict in conflicts:
                print(f"    {conflict}")
    
    print("\n" + "=" * 70)


def demo_local_state_reasoning():
    """Show how actions only care about relevant facts."""
    print("\n" + "=" * 70)
    print("LOCAL STATE REASONING")
    print("=" * 70)
    
    # Create a rich state with lots of entities
    state = GenericState.from_dict({
        "robot": {"holding_count": 0, "capacity": 2, "can_act": True, "holding_type": None},
        "source_table": {"parts_unmachined": 5, "parts_machined": 0},
        "dest_table": {"parts_unmachined": 0, "parts_machined": 0, "capacity": 10},
        "machine": {"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
        "bucket": {"door": "open", "machine_state": "idle", "has_part": False, "part_state": None},
        # Extra entities that exist but are irrelevant to pick_part
        "npc": {"position": (10, 20, 30), "health": 100},
        "camera": {"fov": 60, "position": (0, 5, 10)},
    })
    
    print("\nFull state:")
    for entity, props in state.to_dict().items():
        print(f"  {entity}: {props}")
    
    print("\nExecuting: pick_part(robot, source_table)")
    
    # Show what pick_part actually observes
    schema = PICK_PART
    bindings = {"actor": "robot", "source": "source_table"}
    reads = schema.get_read_set(bindings)
    writes = schema.get_write_set(bindings)
    
    print(f"\nAction reads (observes):")
    for entity, key in sorted(reads):
        value = state.get(entity, key, None)
        print(f"  ({entity}, {key}) = {value}")
    
    print(f"\nAction writes (mutates):")
    for entity, key in sorted(writes):
        value_before = state.get(entity, key, None)
        print(f"  ({entity}, {key}) = {value_before}  [will change]")
    
    print(f"\nAction does NOT observe:")
    all_facts = set()
    for entity, props in state.to_dict().items():
        for key in props:
            all_facts.add((entity, key))
    
    invisible = all_facts - reads - writes
    for entity, key in sorted(invisible):
        value = state.get(entity, key, None)
        print(f"  ({entity}, {key}) = {value}  [invisible to action]")
    
    print("\n" + "=" * 70)


def demo_invariant_checking():
    """Show global invariant validation."""
    print("\n" + "=" * 70)
    print("GLOBAL INVARIANT CHECKING")
    print("=" * 70)
    
    checker = create_shop_invariants()
    
    print(f"\nDefined {len(checker.invariants)} global invariants:")
    for inv in checker.invariants:
        print(f"  - {inv.name}: {inv.description}")
    
    # Valid state
    valid_state = GenericState.from_dict({
        "robot": {"holding_count": 1, "capacity": 2, "can_act": True, "holding_type": "unmachined"},
        "source_table": {"parts_unmachined": 2, "parts_machined": 0},
        "machine": {"door": "closed", "machine_state": "running", "has_part": True, "part_state": "unmachined"},
    })
    
    print("\n--- Checking valid state ---")
    success, violations = checker.check_all(valid_state)
    if success:
        print("✓ All invariants satisfied")
    else:
        print("✗ Violations found:")
        for v in violations:
            print(f"  {v}")
    
    # Invalid state: machine running with door open
    invalid_state1 = GenericState.from_dict({
        "machine": {"door": "open", "machine_state": "running", "has_part": True, "part_state": "unmachined"},
    })
    
    print("\n--- Checking invalid state (door open while running) ---")
    success, violations = checker.check_all(invalid_state1)
    if success:
        print("✓ All invariants satisfied")
    else:
        print("✗ Violations found:")
        for v in violations:
            print(f"  {v}")
    
    # Invalid state: actor over capacity
    invalid_state2 = GenericState.from_dict({
        "robot": {"holding_count": 5, "capacity": 2, "can_act": True},
    })
    
    print("\n--- Checking invalid state (over capacity) ---")
    success, violations = checker.check_all(invalid_state2)
    if success:
        print("✓ All invariants satisfied")
    else:
        print("✗ Violations found:")
        for v in violations:
            print(f"  {v}")
    
    # Invalid state: machine inconsistency
    invalid_state3 = GenericState.from_dict({
        "machine": {"has_part": True, "part_state": None},
    })
    
    print("\n--- Checking invalid state (machine inconsistent) ---")
    success, violations = checker.check_all(invalid_state3)
    if success:
        print("✓ All invariants satisfied")
    else:
        print("✗ Violations found:")
        for v in violations:
            print(f"  {v}")
    
    print("\n" + "=" * 70)


def demo_factored_state_space():
    """Show how factored state reduces explosion."""
    print("\n" + "=" * 70)
    print("STATE SPACE REDUCTION")
    print("=" * 70)
    
    print("\nMonolithic approach:")
    print("  Every action sees the entire global state")
    print("  Two states differ if ANY fact differs")
    print("  State space = product of all entity properties")
    print("  Example: 10 entities × 5 properties × 3 values = 3^50 ≈ 7×10^23 states")
    
    print("\nFactored approach:")
    print("  Each action sees only relevant facts (read/write sets)")
    print("  Two states are equivalent if they match on action's reads")
    print("  State space per action = product of only relevant properties")
    print("  Example: pick_part reads 4 facts → ~3^4 = 81 relevant states")
    
    print("\nBenefit:")
    print("  Irrelevant facts (camera position, NPC health, etc.) don't multiply state space")
    print("  Guards only mention facts the action actually depends on")
    print("  Repair search is exponentially smaller")
    
    # Concrete example
    print("\n--- Concrete Example ---")
    schema = PICK_PART
    print(f"\nAction: {schema.name}")
    print(f"Reads: {len(schema.reads)} predicates")
    print(f"  {sorted(schema.reads)}")
    
    print(f"\nMonolithic state might have 20+ entities with 5+ properties each")
    print(f"But pick_part only cares about these {len(schema.reads)} predicates")
    print(f"State space reduction: ~(3^100) / (3^{len(schema.reads)}) = factor of 3^{100-len(schema.reads)}")
    
    print("\n" + "=" * 70)


if __name__ == "__main__":
    demo_read_write_sets()
    demo_parallelism_detection()
    demo_local_state_reasoning()
    demo_invariant_checking()
    demo_factored_state_space()
    
    print("\n" + "=" * 70)
    print("KEY INSIGHTS")
    print("=" * 70)
    print("""
1. Actions declare what they READ and WRITE - nothing else matters
2. Two actions with disjoint read/write sets can run in parallel
3. Global invariants ensure consistency without polluting action logic
4. State space is exponentially smaller (only relevant facts per action)
5. Guards naturally become minimal (only mention what's actually read)
6. This is the foundation for async/time extensions
""")
