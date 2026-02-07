"""Main entry point demonstrating the ASM system."""
from asm.states import AbstractState, DoorState, LockState, Holding, KeyLocation
from asm.actions import ACTIONS, pick_key, unlock_door, open_door, close_door, lock_door, place_key
from asm.compiler import ASMCompiler, find_path_to_known
from asm.scene import Scene, create_default_scene, observe_scene, apply_action_to_scene


# Define the script - a sequence of imperative steps
SCRIPT = [
    ("pick_key", pick_key),
    ("unlock_door", unlock_door),
    ("open_door", open_door),
    ("close_door", close_door),
    ("lock_door", lock_door),
    ("place_key", place_key),
]


def main():
    # Initial abstract state
    initial = AbstractState(
        door_state=DoorState.CLOSED,
        door_lock=LockState.LOCKED,
        player_holding=Holding.NOTHING,
        key_location=KeyLocation.TABLE,
    )
    
    # Compile the script into an ASM
    compiler = ASMCompiler()
    compiler.compile(initial, SCRIPT)
    
    print("=" * 60)
    print("COMPILED ASM")
    print("=" * 60)
    
    print("\nStates:")
    for state, idx in compiler.states.items():
        print(f"  {idx}: {state}")
    
    print("\nTransitions:")
    for from_id, action, to_id in compiler.transitions:
        print(f"  {from_id} --{action}--> {to_id}")
    
    print("\nDiscriminative Guards:")
    for action, guard in compiler.guards.items():
        print(f"  {action}: {guard}")
    
    # Create a concrete scene
    print("\n" + "=" * 60)
    print("SCENE-BASED STATE RECOGNITION")
    print("=" * 60)
    
    scene = create_default_scene()
    print("\nInitial scene entities:")
    for name, entity in scene.entities.items():
        print(f"  {name}: {entity.properties}")
    
    # Observe abstract state from scene
    observed = observe_scene(scene)
    print(f"\nObserved abstract state: {observed}")
    
    if observed in compiler.states:
        print(f"✓ State is known (ID: {compiler.states[observed]})")
    else:
        print("✗ State is unknown")
    
    # Simulate an unknown state (door unlocked but key on table)
    print("\n" + "=" * 60)
    print("REPAIR FROM UNKNOWN STATE")
    print("=" * 60)
    
    scene.set_property("door", "lock", "unlocked")
    print("\nModified scene (door unlocked manually):")
    for name, entity in scene.entities.items():
        print(f"  {name}: {entity.properties}")
    
    observed = observe_scene(scene)
    print(f"\nObserved abstract state: {observed}")
    
    if observed in compiler.states:
        print(f"✓ State is known (ID: {compiler.states[observed]})")
    else:
        print("✗ State is unknown - finding repair path...")
        repair = find_path_to_known(
            observed,
            known_states=set(compiler.states.keys()),
        )
        
        if repair:
            print(f"✓ Found repair path: {' -> '.join(repair)}")
            
            # Execute repair on scene
            for action_name in repair:
                apply_action_to_scene(scene, action_name)
                print(f"  Executed: {action_name}")
            
            observed = observe_scene(scene)
            print(f"\nAfter repair: {observed}")
            if observed in compiler.states:
                print(f"✓ Now in known state (ID: {compiler.states[observed]})")
        else:
            print("✗ No repair path found")


if __name__ == "__main__":
    main()
