from dataclasses import dataclass
from enum import Enum, auto

class DoorState(Enum):
    OPEN = auto()
    CLOSED = auto()

class LockState(Enum):
    LOCKED = auto()
    UNLOCKED = auto()

class Holding(Enum):
    NOTHING = auto()
    KEY = auto()

class KeyLocation(Enum):
    TABLE = auto()
    PLAYER = auto()


@dataclass(frozen=True)
class AbstractState:
    door_state: DoorState
    door_lock: LockState
    player_holding: Holding
    key_location: KeyLocation


############## ACTIONS ###################

def pick_key(state: AbstractState) -> AbstractState:
    assert state.player_holding == Holding.NOTHING
    assert state.key_location == KeyLocation.TABLE
    return AbstractState(
        door_state=state.door_state,
        door_lock=state.door_lock,
        player_holding=Holding.KEY,
        key_location=KeyLocation.PLAYER,
    )


def unlock_door(state):
    assert state.player_holding == Holding.KEY
    assert state.door_lock == LockState.LOCKED
    return AbstractState(
        door_state=state.door_state,
        door_lock=LockState.UNLOCKED,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def open_door(state):
    assert state.door_lock == LockState.UNLOCKED
    assert state.door_state == DoorState.CLOSED
    return AbstractState(
        door_state=DoorState.OPEN,
        door_lock=state.door_lock,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def close_door(state):
    assert state.door_state == DoorState.OPEN
    return AbstractState(
        door_state=DoorState.CLOSED,
        door_lock=state.door_lock,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def lock_door(state):
    assert state.door_state == DoorState.CLOSED
    assert state.door_lock == LockState.UNLOCKED
    return AbstractState(
        door_state=state.door_state,
        door_lock=LockState.LOCKED,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def place_key(state):
    assert state.player_holding == Holding.KEY
    return AbstractState(
        door_state=state.door_state,
        door_lock=state.door_lock,
        player_holding=Holding.NOTHING,
        key_location=KeyLocation.TABLE,
    )


############ SCRIPT #################

SCRIPT = [
    ("pick_key", pick_key),
    ("unlock_door", unlock_door),
    ("open_door", open_door),
    ("close_door", close_door),
    ("lock_door", lock_door),
    ("place_key", place_key),
]


############### ASM Compiler ############

from collections import defaultdict

action_pre_states = defaultdict(list)

def infer_asm(initial_state, script, iterations=2):
    state = initial_state
    states = {}
    transitions = []

    def intern(s):
        if s not in states:
            states[s] = len(states)
        return states[s]

    for _ in range(iterations):
        for name, action in script:
            s_id = intern(state)
            action_pre_states[name].append(state)

            next_state = action(state)
            t_id = intern(next_state)

            transitions.append((s_id, name, t_id))
            state = next_state

    return states, transitions


def derive_guards(pre_states):
    guards = {}

    for action, states in pre_states.items():
        guard = {}
        fields = states[0].__dataclass_fields__.keys()

        for field in fields:
            values = {getattr(s, field) for s in states}
            if len(values) == 1:
                guard[field] = values.pop()

        guards[action] = guard

    return guards


def guard_holds(state, guard):
    return all(getattr(state, k) == v for k, v in guard.items())

from collections import deque


action_success = defaultdict(list)
action_failure = defaultdict(list)

def try_action(action, state):
    try:
        next_state = action(state)
        return True, next_state
    except AssertionError:
        return False, state


def find_path_to_known(start_state, known_states, guards, max_depth=6):
    visited = set([start_state])
    queue = deque([(start_state, [])])

    while queue:
        state, path = queue.popleft()

        if state in known_states:
            return path  # found repair path

        if len(path) >= max_depth:
            continue

        for action in [pick_key, unlock_door, open_door, close_door, lock_door, place_key]:
            success, next_state = try_action(action, state)
            print("TRY")
            if success:
                print("HOLDS")
                if next_state not in visited:
                    visited.add(next_state)
                    queue.append((next_state, [*path, action]))

    return None  # no repair found


############## LETS GO ###############

initial = AbstractState(
    door_state=DoorState.CLOSED,
    door_lock=LockState.LOCKED,
    player_holding=Holding.NOTHING,
    key_location=KeyLocation.TABLE,
)

states, transitions = infer_asm(initial, SCRIPT)

print("States:")
for s, i in states.items():
    print(i, s)

print("\nTransitions:")
for t in transitions:
    print(t)


print("\nGuards:")
guards = derive_guards(action_pre_states)

for action, guard in guards.items():
    print(action, guard)

########### determine state from scene ##########

def observe_scene(scene) -> AbstractState:
    # lets return an unknown state
    return AbstractState(
        door_state=DoorState.CLOSED,
        door_lock=LockState.UNLOCKED,
        player_holding=Holding.NOTHING,
        key_location=KeyLocation.TABLE,
    )
#    # project real 3D scene → abstract state
#    ...
#
scene = None
#current = observe_scene(scene)

observed = observe_scene(scene)

if observed not in states:
    repair = find_path_to_known(
        observed,
        known_states=set(states.keys()),
        guards=guards
    )

    if repair:
        for action in repair:
            #execute(action)
            print("ACT", action)
    else:
        print("No findy")

#state_id = states[current]
#
#next_action = next(
#    action for (s, action, _) in transitions if s == state_id
#)

