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

