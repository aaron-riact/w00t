"""Scene representation with named entities and state projection."""
from dataclasses import dataclass, field
from typing import Dict, Any, Optional
from enum import Enum, auto

from .states import AbstractState, DoorState, LockState, Holding, KeyLocation


class EntityType(Enum):
    DOOR = auto()
    KEY = auto()
    PLAYER = auto()
    TABLE = auto()


@dataclass
class Entity:
    """A named entity in the scene with properties."""
    name: str
    entity_type: EntityType
    properties: Dict[str, Any] = field(default_factory=dict)
    
    def __hash__(self):
        return hash(self.name)


@dataclass
class Scene:
    """A scene containing named entities with observable state.
    
    This represents the "concrete" world that we project onto abstract states.
    """
    entities: Dict[str, Entity] = field(default_factory=dict)
    
    def add_entity(self, name: str, entity_type: EntityType, **properties) -> Entity:
        """Add a named entity to the scene."""
        entity = Entity(name=name, entity_type=entity_type, properties=properties)
        self.entities[name] = entity
        return entity
    
    def get(self, name: str) -> Optional[Entity]:
        """Get an entity by name."""
        return self.entities.get(name)
    
    def set_property(self, name: str, prop: str, value: Any):
        """Set a property on a named entity."""
        if name in self.entities:
            self.entities[name].properties[prop] = value
    
    def get_property(self, name: str, prop: str, default=None) -> Any:
        """Get a property from a named entity."""
        entity = self.entities.get(name)
        if entity:
            return entity.properties.get(prop, default)
        return default


def create_default_scene() -> Scene:
    """Create the default scene with door, key, player, and table."""
    scene = Scene()
    scene.add_entity("door", EntityType.DOOR, state="closed", lock="locked")
    scene.add_entity("key", EntityType.KEY, location="table")
    scene.add_entity("player", EntityType.PLAYER, holding=None)
    scene.add_entity("table", EntityType.TABLE)
    return scene


def observe_scene(scene: Scene) -> AbstractState:
    """Project a concrete scene onto an abstract state.
    
    This is the "symbol grounding" step - converting rich scene data
    into the discrete symbolic state space used by the ASM.
    """
    # Map door state
    door_state_str = scene.get_property("door", "state", "closed")
    door_state = DoorState.OPEN if door_state_str == "open" else DoorState.CLOSED
    
    # Map lock state  
    door_lock_str = scene.get_property("door", "lock", "locked")
    door_lock = LockState.UNLOCKED if door_lock_str == "unlocked" else LockState.LOCKED
    
    # Map player holding
    holding_str = scene.get_property("player", "holding")
    player_holding = Holding.KEY if holding_str == "key" else Holding.NOTHING
    
    # Map key location
    key_loc_str = scene.get_property("key", "location", "table")
    key_location = KeyLocation.PLAYER if key_loc_str == "player" else KeyLocation.TABLE
    
    return AbstractState(
        door_state=door_state,
        door_lock=door_lock,
        player_holding=player_holding,
        key_location=key_location,
    )


def apply_action_to_scene(scene: Scene, action_name: str) -> Scene:
    """Apply an action's effects to the concrete scene.
    
    This updates the scene properties to reflect what the action does.
    """
    if action_name == "pick_key":
        scene.set_property("player", "holding", "key")
        scene.set_property("key", "location", "player")
    elif action_name == "place_key":
        scene.set_property("player", "holding", None)
        scene.set_property("key", "location", "table")
    elif action_name == "unlock_door":
        scene.set_property("door", "lock", "unlocked")
    elif action_name == "lock_door":
        scene.set_property("door", "lock", "locked")
    elif action_name == "open_door":
        scene.set_property("door", "state", "open")
    elif action_name == "close_door":
        scene.set_property("door", "state", "closed")
    
    return scene
