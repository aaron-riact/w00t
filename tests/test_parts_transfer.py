"""Tests for simple parts transfer between tables."""
import pytest
from asm.generic_state import create_initial_state
from asm.generic_actions import pick_part, place_part, try_generic_action
from asm.generic_compiler import GenericASMCompiler, create_script


class TestPartsTransfer:
    """Tests for transferring parts from one table to another."""
    
    @pytest.fixture
    def transfer_state(self):
        """Initial state: 3 parts on source, none on dest."""
        return create_initial_state(
            robot={"holding_count": 0, "holding_type": None, "capacity": 1, "can_act": True},
            source={"parts_unmachined": 3, "parts_machined": 0},
            dest={"parts_unmachined": 0, "parts_machined": 0},
        )
    
    @pytest.fixture  
    def transfer_script(self):
        """Script to transfer one part from source to dest."""
        return create_script(
            ("pick_part", {"actor": "robot", "source": "source"}),
            ("place_part", {"actor": "robot", "target": "dest"}),
        )
    
    def test_transfer_one_part(self, transfer_state, transfer_script):
        """Transfer one part from source to dest."""
        state = transfer_state
        compiler = GenericASMCompiler()
        
        for step in transfer_script:
            ok, state = compiler.execute_step(state, step)
            assert ok
        
        assert state.get("source", "parts_unmachined") == 2
        assert state.get("dest", "parts_unmachined") == 1
        assert state.get("robot", "holding_count") == 0
    
    def test_transfer_all_parts(self, transfer_state, transfer_script):
        """Transfer all 3 parts from source to dest."""
        full_script = transfer_script * 3
        
        compiler = GenericASMCompiler()
        compiler.compile(transfer_state, full_script, max_iterations=1)
        
        # Execute to get final state
        state = transfer_state
        for step in full_script:
            ok, state = compiler.execute_step(state, step)
            assert ok
        
        assert state.get("source", "parts_unmachined") == 0
        assert state.get("dest", "parts_unmachined") == 3
    
    def test_transfer_creates_correct_states(self, transfer_state, transfer_script):
        """Compiler should discover states for each quantity combination."""
        # For 3 parts: 
        # (3,0) -> (2,0) holding -> (2,1) -> (1,1) holding -> (1,2) -> (0,2) holding -> (0,3)
        # That's 7 unique states
        full_script = transfer_script * 3
        
        compiler = GenericASMCompiler()
        compiler.compile(transfer_state, full_script, max_iterations=1)
        
        assert len(compiler.states) == 7  # 4 "resting" + 3 "holding" states
    
    def test_script_stops_when_source_empty(self, transfer_state, transfer_script):
        """Script should fail gracefully when source is empty."""
        # Try to transfer 4 parts when only 3 exist
        full_script = transfer_script * 4
        
        compiler = GenericASMCompiler()
        
        state = transfer_state
        success_count = 0
        for step in full_script:
            ok, state = compiler.execute_step(state, step)
            if ok:
                success_count += 1
            else:
                break
        
        # Should succeed for 3 complete cycles (6 steps) then fail on 7th
        assert success_count == 6


class TestRobotWithHigherCapacity:
    """Tests for robot that can hold multiple parts."""
    
    @pytest.fixture
    def multi_capacity_state(self):
        """Robot with capacity 2."""
        return create_initial_state(
            robot={"holding_count": 0, "holding_type": None, "capacity": 2, "can_act": True},
            source={"parts_unmachined": 4, "parts_machined": 0},
            dest={"parts_unmachined": 0, "parts_machined": 0},
        )
    
    def test_pick_two_parts(self, multi_capacity_state):
        """Robot can pick two parts."""
        state = multi_capacity_state
        
        # Pick first part
        ok, state = try_generic_action(pick_part, state, actor="robot", source="source")
        assert ok
        assert state.get("robot", "holding_count") == 1
        
        # Pick second part
        ok, state = try_generic_action(pick_part, state, actor="robot", source="source")
        assert ok
        assert state.get("robot", "holding_count") == 2
        assert state.get("source", "parts_unmachined") == 2
    
    def test_cannot_pick_over_capacity(self, multi_capacity_state):
        """Robot cannot pick more than capacity."""
        state = multi_capacity_state.update({
            "robot": {"holding_count": 2, "holding_type": "unmachined"}
        })
        
        ok, _ = try_generic_action(pick_part, state, actor="robot", source="source")
        assert not ok
    
    def test_place_reduces_holding_count(self, multi_capacity_state):
        """Place reduces holding count by 1."""
        state = multi_capacity_state.update({
            "robot": {"holding_count": 2, "holding_type": "unmachined"}
        })
        
        # Place one
        ok, state = try_generic_action(place_part, state, actor="robot", target="dest")
        assert ok
        assert state.get("robot", "holding_count") == 1
        assert state.get("robot", "holding_type") == "unmachined"  # still holding one
        
        # Place another
        ok, state = try_generic_action(place_part, state, actor="robot", target="dest")
        assert ok
        assert state.get("robot", "holding_count") == 0
        assert state.get("robot", "holding_type") is None  # nothing left
        assert state.get("dest", "parts_unmachined") == 2
