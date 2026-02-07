"""Actions that transform abstract state."""
from .states import AbstractState, DoorState, LockState, Holding, KeyLocation


def pick_key(state: AbstractState) -> AbstractState:
    """Player picks up the key from the table."""
    assert state.player_holding == Holding.NOTHING
    assert state.key_location == KeyLocation.TABLE
    return AbstractState(
        door_state=state.door_state,
        door_lock=state.door_lock,
        player_holding=Holding.KEY,
        key_location=KeyLocation.PLAYER,
    )


def unlock_door(state: AbstractState) -> AbstractState:
    """Player unlocks the door with the key."""
    assert state.player_holding == Holding.KEY
    assert state.door_lock == LockState.LOCKED
    return AbstractState(
        door_state=state.door_state,
        door_lock=LockState.UNLOCKED,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def open_door(state: AbstractState) -> AbstractState:
    """Player opens the unlocked door."""
    assert state.door_lock == LockState.UNLOCKED
    assert state.door_state == DoorState.CLOSED
    return AbstractState(
        door_state=DoorState.OPEN,
        door_lock=state.door_lock,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def close_door(state: AbstractState) -> AbstractState:
    """Player closes the open door."""
    assert state.door_state == DoorState.OPEN
    return AbstractState(
        door_state=DoorState.CLOSED,
        door_lock=state.door_lock,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def lock_door(state: AbstractState) -> AbstractState:
    """Player locks the closed door with the key."""
    assert state.door_state == DoorState.CLOSED
    assert state.door_lock == LockState.UNLOCKED
    return AbstractState(
        door_state=state.door_state,
        door_lock=LockState.LOCKED,
        player_holding=state.player_holding,
        key_location=state.key_location,
    )


def place_key(state: AbstractState) -> AbstractState:
    """Player places the key on the table."""
    assert state.player_holding == Holding.KEY
    return AbstractState(
        door_state=state.door_state,
        door_lock=state.door_lock,
        player_holding=Holding.NOTHING,
        key_location=KeyLocation.TABLE,
    )


# Action registry for use by the compiler and planner
ACTIONS = {
    "pick_key": pick_key,
    "unlock_door": unlock_door,
    "open_door": open_door,
    "close_door": close_door,
    "lock_door": lock_door,
    "place_key": place_key,
}
