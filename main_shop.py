"""Machine shop demo - processing parts from source to dest table via machine."""
from asm.generic_state import GenericState, create_initial_state
from asm.generic_actions import GENERIC_ACTIONS
from asm.generic_compiler import GenericASMCompiler, ScriptStep, create_script


def create_shop_state(num_parts: int = 3) -> GenericState:
    """Create initial machine shop state with N unmachined parts."""
    return create_initial_state(
        robot={"holding_count": 0, "holding_type": None, "capacity": 1},
        source_table={"parts_unmachined": num_parts, "parts_machined": 0},
        dest_table={"parts_unmachined": 0, "parts_machined": 0},
        machine={"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
    )


def create_machining_cycle() -> list:
    """Create the script for one machining cycle.
    
    This script processes one part:
    1. Pick part from source table
    2. Load into machine
    3. Machine the part
    4. Unload and place on dest table
    """
    return create_script(
        # Pick part from source
        ("pick_part", {"actor": "robot", "source": "source_table"}),
        # Load into machine
        ("open_door", {"actor": "robot", "target": "machine"}),
        ("load_machine", {"actor": "robot", "machine": "machine"}),
        ("close_door", {"actor": "robot", "target": "machine"}),
        # Machine the part (start + wait for finish)
        ("start_machine", {"actor": "robot", "machine": "machine"}),
        ("machine_finishes", {"machine": "machine"}),
        # Unload and place on dest
        ("open_door", {"actor": "robot", "target": "machine"}),
        ("unload_machine", {"actor": "robot", "machine": "machine"}),
        ("close_door", {"actor": "robot", "target": "machine"}),
        ("place_part", {"actor": "robot", "target": "dest_table"}),
    )


def main():
    num_parts = 3
    print(f"=" * 60)
    print(f"MACHINE SHOP DEMO - Processing {num_parts} parts")
    print("=" * 60)
    
    # Create initial state
    initial_state = create_shop_state(num_parts)
    print(f"\nInitial state:")
    for entity, props in sorted(initial_state.entities().items()):
        print(f"  {entity}: {props}")
    
    # Create script for all parts (repeat the cycle N times)
    one_cycle = create_machining_cycle()
    full_script = one_cycle * num_parts
    
    print(f"\nScript ({len(one_cycle)} steps per part, {len(full_script)} total):")
    for i, step in enumerate(one_cycle):
        print(f"  {i+1}. {step}")
    print(f"  ... (repeated {num_parts} times)")
    
    # Compile the script
    compiler = GenericASMCompiler()
    compiler.compile(initial_state, full_script, max_iterations=1)
    
    print(f"\n" + "=" * 60)
    print("COMPILED ASM")
    print("=" * 60)
    print(f"\nUnique states discovered: {len(compiler.states)}")
    print(f"Transitions recorded: {len(compiler.transitions)}")
    
    # Execute and show progress
    print(f"\n" + "=" * 60)
    print("EXECUTION TRACE")
    print("=" * 60)
    
    state = initial_state
    for i, step in enumerate(full_script):
        ok, state = compiler.execute_step(state, step)
        if not ok:
            print(f"\n  ❌ Step {i+1} FAILED: {step}")
            break
        
        # Show progress at end of each cycle
        if (i + 1) % len(one_cycle) == 0:
            cycle_num = (i + 1) // len(one_cycle)
            print(f"\n  After cycle {cycle_num}:")
            print(f"    source_table: {state.get('source_table', 'parts_unmachined')} unmachined")
            print(f"    dest_table: {state.get('dest_table', 'parts_machined')} machined")
    
    print(f"\n" + "=" * 60)
    print("FINAL STATE")
    print("=" * 60)
    for entity, props in sorted(state.entities().items()):
        print(f"  {entity}: {props}")
    
    # Demo repair from unknown state
    print(f"\n" + "=" * 60)
    print("REPAIR FROM UNKNOWN STATE")
    print("=" * 60)
    
    # Create a truly unknown state: robot not holding anything, but door is open
    # This never happens in normal script flow (door opens only when holding part)
    unknown_state = create_initial_state(
        robot={"holding_count": 0, "holding_type": None, "capacity": 1},
        source_table={"parts_unmachined": 2, "parts_machined": 0},  # matches state after 1st pick
        dest_table={"parts_unmachined": 0, "parts_machined": 1},    # 1 part done
        machine={"door": "open", "machine_state": "idle", "has_part": False, "part_state": None},
    )
    
    print(f"\nUnknown state (door open but robot empty - anomaly!):")
    for entity, props in sorted(unknown_state.entities().items()):
        print(f"  {entity}: {props}")
    
    is_known = unknown_state in compiler.states
    print(f"\nState is known: {is_known}")
    
    if not is_known:
        paths = compiler.find_repair_paths(
            unknown_state,
            max_depth=10,
            max_paths=3
        )
        
        print(f"\nFound {len(paths)} repair path(s):")
        for i, path in enumerate(paths):
            print(f"\n  Path {i+1} ({len(path.steps)} steps):")
            for step in path.steps:
                print(f"    - {step}")


if __name__ == "__main__":
    main()
