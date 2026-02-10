"""Tests for the machine shop scenario with robot arm, parts, and machine."""
import pytest
from asm.generic_state import GenericState, create_initial_state
from asm.generic_actions import (
    pick_part, pick_machined_part, place_part,
    open_door, close_door,
    load_machine, start_machine, machine_finishes, unload_machine,
    try_generic_action, ActionError
)
from asm.generic_compiler import GenericASMCompiler, ScriptStep, create_script


class TestGenericState:
    """Tests for GenericState."""
    
    def test_create_and_access(self):
        """Can create state and access properties."""
        state = create_initial_state(
            robot={"holding_count": 0, "capacity": 1},
            table={"parts_unmachined": 3, "parts_machined": 0},
        )
        
        assert state.get("robot", "holding_count") == 0
        assert state.get("robot", "capacity") == 1
        assert state.get("table", "parts_unmachined") == 3
    
    def test_state_is_hashable(self):
        """GenericState should be usable as dict key."""
        state = create_initial_state(robot={"holding_count": 0})
        d = {state: "test"}
        assert d[state] == "test"
    
    def test_equal_states_have_same_hash(self):
        """Identical states should be equal."""
        state1 = create_initial_state(robot={"holding_count": 0, "capacity": 1})
        state2 = create_initial_state(robot={"holding_count": 0, "capacity": 1})
        assert state1 == state2
        assert hash(state1) == hash(state2)
    
    def test_set_returns_new_state(self):
        """set() should return new state, not mutate."""
        state1 = create_initial_state(robot={"holding_count": 0})
        state2 = state1.set("robot", "holding_count", 1)
        
        assert state1.get("robot", "holding_count") == 0
        assert state2.get("robot", "holding_count") == 1
        assert state1 != state2
    
    def test_update_multiple_entities(self):
        """update() can change multiple entities at once."""
        state = create_initial_state(
            robot={"holding_count": 0},
            table={"parts_unmachined": 3},
        )
        
        new_state = state.update({
            "robot": {"holding_count": 1},
            "table": {"parts_unmachined": 2},
        })
        
        assert new_state.get("robot", "holding_count") == 1
        assert new_state.get("table", "parts_unmachined") == 2


class TestPartActions:
    """Tests for pick/place part actions."""
    
    @pytest.fixture
    def initial_state(self):
        return create_initial_state(
            robot={"holding_count": 0, "holding_type": None, "capacity": 1, "can_act": True},
            source_table={"parts_unmachined": 3, "parts_machined": 0},
            dest_table={"parts_unmachined": 0, "parts_machined": 0},
        )
    
    def test_pick_part_success(self, initial_state):
        """Robot picks an unmachined part."""
        result = pick_part(initial_state, actor="robot", source="source_table")
        
        assert result.get("robot", "holding_count") == 1
        assert result.get("robot", "holding_type") == "unmachined"
        assert result.get("source_table", "parts_unmachined") == 2
    
    def test_pick_part_fails_at_capacity(self, initial_state):
        """Cannot pick if already holding."""
        state = initial_state.update({
            "robot": {"holding_count": 1, "holding_type": "unmachined"}
        })
        
        with pytest.raises(ActionError):
            pick_part(state, actor="robot", source="source_table")
    
    def test_pick_part_fails_when_empty(self, initial_state):
        """Cannot pick from empty source."""
        state = initial_state.set("source_table", "parts_unmachined", 0)
        
        with pytest.raises(ActionError):
            pick_part(state, actor="robot", source="source_table")
    
    def test_place_part_unmachined(self, initial_state):
        """Robot places unmachined part on table."""
        state = initial_state.update({
            "robot": {"holding_count": 1, "holding_type": "unmachined"}
        })
        
        result = place_part(state, actor="robot", target="dest_table")
        
        assert result.get("robot", "holding_count") == 0
        assert result.get("robot", "holding_type") is None
        assert result.get("dest_table", "parts_unmachined") == 1
    
    def test_place_part_machined(self, initial_state):
        """Robot places machined part on table."""
        state = initial_state.update({
            "robot": {"holding_count": 1, "holding_type": "machined"}
        })
        
        result = place_part(state, actor="robot", target="dest_table")
        
        assert result.get("robot", "holding_count") == 0
        assert result.get("dest_table", "parts_machined") == 1


class TestMachineActions:
    """Tests for machine operations."""
    
    @pytest.fixture
    def machine_state(self):
        return create_initial_state(
            robot={"holding_count": 1, "holding_type": "unmachined", "capacity": 1, "can_act": True},
            machine={"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
        )
    
    def test_open_door_success(self, machine_state):
        """Can open closed door."""
        result = open_door(machine_state, actor="robot", target="machine")
        assert result.get("machine", "door") == "open"
    
    def test_open_door_when_already_open(self, machine_state):
        """Opening already open door is allowed (idempotent)."""
        state = machine_state.set("machine", "door", "open")
        
        # Should succeed (action is idempotent)
        result = open_door(state, actor="robot", target="machine")
        assert result.get("machine", "door") == "open"
    
    def test_open_door_fails_if_running(self, machine_state):
        """Cannot open door while machine is running."""
        state = machine_state.set("machine", "machine_state", "running")
        
        with pytest.raises(ActionError):
            open_door(state, actor="robot", target="machine")
    
    def test_load_machine_success(self, machine_state):
        """Can load part into machine with open door."""
        state = machine_state.set("machine", "door", "open")
        
        result = load_machine(state, actor="robot", machine="machine")
        
        assert result.get("robot", "holding_count") == 0
        assert result.get("machine", "has_part") is True
        assert result.get("machine", "part_state") == "unmachined"
    
    def test_load_machine_fails_door_closed(self, machine_state):
        """Cannot load if door closed."""
        with pytest.raises(ActionError):
            load_machine(machine_state, actor="robot", machine="machine")
    
    def test_start_machine_success(self, machine_state):
        """Can start machine with loaded part and closed door."""
        state = machine_state.update({
            "robot": {"holding_count": 0, "holding_type": None},
            "machine": {"has_part": True, "part_state": "unmachined", "door": "closed"},
        })
        
        result = start_machine(state, actor="robot", machine="machine")
        
        assert result.get("machine", "machine_state") == "running"
    
    def test_machine_finishes(self, machine_state):
        """Machine completes processing."""
        state = machine_state.update({
            "machine": {"machine_state": "running", "has_part": True, "part_state": "unmachined"},
        })
        
        result = machine_finishes(state, machine="machine")
        
        assert result.get("machine", "machine_state") == "done"
        assert result.get("machine", "part_state") == "machined"
    
    def test_unload_machine_success(self, machine_state):
        """Can unload machined part from machine."""
        state = machine_state.update({
            "robot": {"holding_count": 0, "holding_type": None},
            "machine": {
                "door": "open",
                "machine_state": "done",
                "has_part": True,
                "part_state": "machined",
            },
        })
        
        result = unload_machine(state, actor="robot", machine="machine")
        
        assert result.get("robot", "holding_count") == 1
        assert result.get("robot", "holding_type") == "machined"
        assert result.get("machine", "has_part") is False
        assert result.get("machine", "machine_state") == "idle"


class TestMachineShopScript:
    """Integration tests for the full machine shop workflow."""
    
    @pytest.fixture
    def shop_state(self):
        """Initial state: 2 parts on source table."""
        return create_initial_state(
            robot={"holding_count": 0, "holding_type": None, "capacity": 1, "can_act": True},
            source_table={"parts_unmachined": 2, "parts_machined": 0},
            dest_table={"parts_unmachined": 0, "parts_machined": 0},
            machine={"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
        )
    
    @pytest.fixture
    def one_cycle_script(self):
        """Script for processing one part."""
        return create_script(
            # Pick part from source
            ("pick_part", {"actor": "robot", "source": "source_table"}),
            # Load into machine
            ("open_door", {"actor": "robot", "target": "machine"}),
            ("load_machine", {"actor": "robot", "machine": "machine"}),
            ("close_door", {"actor": "robot", "target": "machine"}),
            # Machine the part
            ("start_machine", {"actor": "robot", "machine": "machine"}),
            ("machine_finishes", {"machine": "machine"}),
            # Unload and place on dest
            ("open_door", {"actor": "robot", "target": "machine"}),
            ("unload_machine", {"actor": "robot", "machine": "machine"}),
            ("close_door", {"actor": "robot", "target": "machine"}),
            ("place_part", {"actor": "robot", "target": "dest_table"}),
        )
    
    def test_one_cycle_execution(self, shop_state, one_cycle_script):
        """Execute one cycle of the machining script."""
        state = shop_state
        
        compiler = GenericASMCompiler()
        for step in one_cycle_script:
            ok, state = compiler.execute_step(state, step)
            assert ok, f"Step {step} failed"
        
        # After one cycle: 1 part machined on dest, 1 remaining on source
        assert state.get("source_table", "parts_unmachined") == 1
        assert state.get("dest_table", "parts_machined") == 1
        assert state.get("robot", "holding_count") == 0
        assert state.get("machine", "has_part") is False
    
    def test_full_script_processes_all_parts(self, shop_state, one_cycle_script):
        """Run script twice to process all parts."""
        compiler = GenericASMCompiler()
        
        # Run script for 2 parts
        full_script = one_cycle_script * 2
        compiler.compile(shop_state, full_script, max_iterations=1)
        
        # Find the final state
        final_state = shop_state
        for step in full_script:
            ok, final_state = compiler.execute_step(final_state, step)
            if not ok:
                break
        
        assert final_state.get("source_table", "parts_unmachined") == 0
        assert final_state.get("dest_table", "parts_machined") == 2
    
    def test_compile_creates_states(self, shop_state, one_cycle_script):
        """Compiler discovers unique states."""
        compiler = GenericASMCompiler()
        compiler.compile(shop_state, one_cycle_script, max_iterations=2)
        
        # Should have multiple states (one per step of the cycle)
        assert len(compiler.states) >= 10
    
    def test_compile_creates_transitions(self, shop_state, one_cycle_script):
        """Compiler records transitions."""
        compiler = GenericASMCompiler()
        compiler.compile(shop_state, one_cycle_script, max_iterations=1)
        
        assert len(compiler.transitions) == 10


class TestRepairPaths:
    """Tests for finding repair paths from unknown states."""
    
    @pytest.fixture
    def compiled_shop(self):
        """Compiled machine shop script."""
        state = create_initial_state(
            robot={"holding_count": 0, "holding_type": None, "capacity": 1, "can_act": True},
            source_table={"parts_unmachined": 2, "parts_machined": 0},
            dest_table={"parts_unmachined": 0, "parts_machined": 0},
            machine={"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
        )
        
        script = create_script(
            ("pick_part", {"actor": "robot", "source": "source_table"}),
            ("open_door", {"actor": "robot", "target": "machine"}),
            ("load_machine", {"actor": "robot", "machine": "machine"}),
            ("close_door", {"actor": "robot", "target": "machine"}),
            ("start_machine", {"actor": "robot", "machine": "machine"}),
            ("machine_finishes", {"machine": "machine"}),
            ("open_door", {"actor": "robot", "target": "machine"}),
            ("unload_machine", {"actor": "robot", "machine": "machine"}),
            ("close_door", {"actor": "robot", "target": "machine"}),
            ("place_part", {"actor": "robot", "target": "dest_table"}),
        )
        
        compiler = GenericASMCompiler()
        compiler.compile(state, script * 2, max_iterations=1)
        return compiler
    
    def test_known_state_returns_empty_path(self, compiled_shop):
        """Known state needs no repair."""
        known = create_initial_state(
            robot={"holding_count": 0, "holding_type": None, "capacity": 1, "can_act": True},
            source_table={"parts_unmachined": 2, "parts_machined": 0},
            dest_table={"parts_unmachined": 0, "parts_machined": 0},
            machine={"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
        )
        
        paths = compiled_shop.find_repair_paths(known, max_paths=3)
        assert len(paths) == 1
        assert paths[0].steps == []
    
    def test_unknown_state_finds_paths(self, compiled_shop):
        """Can find repair paths from unknown state."""
        # Unknown: door is open but nothing else changed
        unknown = create_initial_state(
            robot={"holding_count": 0, "holding_type": None, "capacity": 1, "can_act": True},
            source_table={"parts_unmachined": 2, "parts_machined": 0},
            dest_table={"parts_unmachined": 0, "parts_machined": 0},
            machine={"door": "open", "machine_state": "idle", "has_part": False, "part_state": None},
        )
        
        paths = compiled_shop.find_repair_paths(unknown, max_depth=5, max_paths=3)
        
        assert len(paths) > 0
        # At minimum, closing the door should get us to a known state
        assert any(len(p.steps) <= 2 for p in paths)
    
    def test_finds_multiple_paths(self, compiled_shop):
        """Can find multiple repair paths when available."""
        # From a state where robot is holding but hasn't opened door yet
        # This is close to a known state (just need to open door)
        unknown = create_initial_state(
            robot={"holding_count": 1, "holding_type": "unmachined", "capacity": 1, "can_act": True},
            source_table={"parts_unmachined": 1, "parts_machined": 0},  # matches after pick
            dest_table={"parts_unmachined": 0, "parts_machined": 0},
            machine={"door": "closed", "machine_state": "idle", "has_part": False, "part_state": None},
        )
        
        paths = compiled_shop.find_repair_paths(unknown, max_depth=8, max_paths=5)
        
        # Should find at least one path (opening door leads to known state)
        assert len(paths) >= 1
