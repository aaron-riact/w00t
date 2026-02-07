"""Tests for the ASM system."""
import pytest
from asm.states import AbstractState, DoorState, LockState, Holding, KeyLocation
from asm.actions import (
    ACTIONS, pick_key, unlock_door, open_door, close_door, lock_door, place_key
)
from asm.compiler import ASMCompiler, try_action, find_path_to_known
from asm.scene import Scene, create_default_scene, observe_scene, apply_action_to_scene


class TestAbstractState:
    """Tests for AbstractState."""
    
    def test_state_is_hashable(self):
        """AbstractState should be usable as dict key."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        d = {state: "test"}
        assert d[state] == "test"
    
    def test_equal_states_have_same_hash(self):
        """Two identical states should be equal and have same hash."""
        state1 = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        state2 = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        assert state1 == state2
        assert hash(state1) == hash(state2)


class TestActions:
    """Tests for individual actions."""
    
    @pytest.fixture
    def initial_state(self):
        return AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
    
    def test_pick_key_success(self, initial_state):
        """Pick key when player has nothing and key is on table."""
        result = pick_key(initial_state)
        assert result.player_holding == Holding.KEY
        assert result.key_location == KeyLocation.PLAYER
    
    def test_pick_key_fails_when_already_holding(self, initial_state):
        """Cannot pick key if already holding something."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.KEY,
            key_location=KeyLocation.TABLE,
        )
        with pytest.raises(AssertionError):
            pick_key(state)
    
    def test_pick_key_fails_when_key_not_on_table(self, initial_state):
        """Cannot pick key if it's not on the table."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.PLAYER,
        )
        with pytest.raises(AssertionError):
            pick_key(state)
    
    def test_unlock_door_success(self):
        """Unlock door when holding key and door is locked."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.KEY,
            key_location=KeyLocation.PLAYER,
        )
        result = unlock_door(state)
        assert result.door_lock == LockState.UNLOCKED
    
    def test_unlock_door_fails_without_key(self):
        """Cannot unlock door without key."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        with pytest.raises(AssertionError):
            unlock_door(state)
    
    def test_open_door_success(self):
        """Open door when unlocked and closed."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.UNLOCKED,
            player_holding=Holding.KEY,
            key_location=KeyLocation.PLAYER,
        )
        result = open_door(state)
        assert result.door_state == DoorState.OPEN
    
    def test_open_door_fails_when_locked(self):
        """Cannot open locked door."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.KEY,
            key_location=KeyLocation.PLAYER,
        )
        with pytest.raises(AssertionError):
            open_door(state)
    
    def test_close_door_success(self):
        """Close open door."""
        state = AbstractState(
            door_state=DoorState.OPEN,
            door_lock=LockState.UNLOCKED,
            player_holding=Holding.KEY,
            key_location=KeyLocation.PLAYER,
        )
        result = close_door(state)
        assert result.door_state == DoorState.CLOSED
    
    def test_lock_door_success(self):
        """Lock closed unlocked door with key."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.UNLOCKED,
            player_holding=Holding.KEY,
            key_location=KeyLocation.PLAYER,
        )
        result = lock_door(state)
        assert result.door_lock == LockState.LOCKED
    
    def test_place_key_success(self):
        """Place key on table."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.KEY,
            key_location=KeyLocation.PLAYER,
        )
        result = place_key(state)
        assert result.player_holding == Holding.NOTHING
        assert result.key_location == KeyLocation.TABLE


class TestTryAction:
    """Tests for try_action helper."""
    
    def test_try_action_returns_success(self):
        """try_action returns (True, new_state) on success."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        success, result = try_action(pick_key, state)
        assert success is True
        assert result.player_holding == Holding.KEY
    
    def test_try_action_returns_failure(self):
        """try_action returns (False, original_state) on failure."""
        state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.KEY,  # already holding
            key_location=KeyLocation.TABLE,
        )
        success, result = try_action(pick_key, state)
        assert success is False
        assert result == state


class TestASMCompiler:
    """Tests for the ASM compiler."""
    
    @pytest.fixture
    def script(self):
        return [
            ("pick_key", pick_key),
            ("unlock_door", unlock_door),
            ("open_door", open_door),
            ("close_door", close_door),
            ("lock_door", lock_door),
            ("place_key", place_key),
        ]
    
    @pytest.fixture
    def initial_state(self):
        return AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
    
    def test_compile_creates_states(self, initial_state, script):
        """Compiler should discover all reachable states."""
        compiler = ASMCompiler()
        compiler.compile(initial_state, script)
        
        # Should have exactly 4 unique states in this script cycle
        assert len(compiler.states) == 4
    
    def test_compile_creates_transitions(self, initial_state, script):
        """Compiler should create transitions for each action."""
        compiler = ASMCompiler()
        compiler.compile(initial_state, script)
        
        # 6 actions * 2 iterations = 12 transitions (with duplicates)
        assert len(compiler.transitions) == 12
    
    def test_script_forms_cycle(self, initial_state, script):
        """Script should form a cycle back to initial state."""
        compiler = ASMCompiler()
        compiler.compile(initial_state, script, iterations=1)
        
        # First transition starts at initial, last should return there
        first_state_id = compiler.transitions[0][0]
        last_state_id = compiler.transitions[-1][2]
        assert first_state_id == last_state_id
    
    def test_discriminative_guards_derived(self, initial_state, script):
        """Compiler should derive guards for actions."""
        compiler = ASMCompiler()
        compiler.compile(initial_state, script)
        
        # pick_key should require NOTHING held and key on TABLE
        assert "pick_key" in compiler.guards
        pick_key_guard = compiler.guards["pick_key"]
        assert pick_key_guard.get("player_holding") == Holding.NOTHING
        assert pick_key_guard.get("key_location") == KeyLocation.TABLE
    
    def test_exploration_collects_failures(self, initial_state, script):
        """Exploration should find states where actions fail."""
        compiler = ASMCompiler()
        compiler.compile(initial_state, script)
        
        # Should have failure examples for most actions
        assert len(compiler.action_failure) > 0


class TestFindPathToKnown:
    """Tests for the repair path finder."""
    
    @pytest.fixture
    def compiled_states(self):
        initial = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        script = [
            ("pick_key", pick_key),
            ("unlock_door", unlock_door),
            ("open_door", open_door),
            ("close_door", close_door),
            ("lock_door", lock_door),
            ("place_key", place_key),
        ]
        compiler = ASMCompiler()
        compiler.compile(initial, script)
        return set(compiler.states.keys())
    
    def test_known_state_returns_empty_path(self, compiled_states):
        """If starting state is known, return empty path."""
        known_state = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.LOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        path = find_path_to_known(known_state, compiled_states)
        assert path == []
    
    def test_unknown_state_finds_repair(self, compiled_states):
        """Should find a path from unknown to known state."""
        # Unknown state: door unlocked but key on table, player empty
        unknown = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.UNLOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        path = find_path_to_known(unknown, compiled_states)
        assert path is not None
        assert len(path) > 0
    
    def test_repair_path_is_valid(self, compiled_states):
        """Executing repair path should reach a known state."""
        unknown = AbstractState(
            door_state=DoorState.CLOSED,
            door_lock=LockState.UNLOCKED,
            player_holding=Holding.NOTHING,
            key_location=KeyLocation.TABLE,
        )
        path = find_path_to_known(unknown, compiled_states)
        
        # Execute the path
        state = unknown
        for action_name in path:
            state = ACTIONS[action_name](state)
        
        assert state in compiled_states


class TestScene:
    """Tests for Scene and state observation."""
    
    def test_create_default_scene(self):
        """Default scene should have door, key, player, table."""
        scene = create_default_scene()
        assert "door" in scene.entities
        assert "key" in scene.entities
        assert "player" in scene.entities
        assert "table" in scene.entities
    
    def test_set_and_get_property(self):
        """Should be able to set and get entity properties."""
        scene = Scene()
        scene.add_entity("test", None, foo="bar")
        
        assert scene.get_property("test", "foo") == "bar"
        
        scene.set_property("test", "foo", "baz")
        assert scene.get_property("test", "foo") == "baz"
    
    def test_observe_scene_initial(self):
        """Observing default scene should give initial abstract state."""
        scene = create_default_scene()
        state = observe_scene(scene)
        
        assert state.door_state == DoorState.CLOSED
        assert state.door_lock == LockState.LOCKED
        assert state.player_holding == Holding.NOTHING
        assert state.key_location == KeyLocation.TABLE
    
    def test_observe_scene_after_changes(self):
        """Scene changes should be reflected in observed state."""
        scene = create_default_scene()
        
        scene.set_property("door", "state", "open")
        scene.set_property("door", "lock", "unlocked")
        scene.set_property("player", "holding", "key")
        scene.set_property("key", "location", "player")
        
        state = observe_scene(scene)
        
        assert state.door_state == DoorState.OPEN
        assert state.door_lock == LockState.UNLOCKED
        assert state.player_holding == Holding.KEY
        assert state.key_location == KeyLocation.PLAYER
    
    def test_apply_action_to_scene(self):
        """Applying action to scene should update properties."""
        scene = create_default_scene()
        
        apply_action_to_scene(scene, "pick_key")
        
        assert scene.get_property("player", "holding") == "key"
        assert scene.get_property("key", "location") == "player"
    
    def test_scene_and_abstract_state_stay_in_sync(self):
        """Applying actions to scene should match abstract state changes."""
        scene = create_default_scene()
        initial = observe_scene(scene)
        
        # Apply pick_key to both
        abstract_result = pick_key(initial)
        apply_action_to_scene(scene, "pick_key")
        scene_result = observe_scene(scene)
        
        assert abstract_result == scene_result
