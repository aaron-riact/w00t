"""Generic ASM Compiler for parameterized actions.

This compiler works with GenericState and actions that take named entity
parameters, allowing the same action definitions to work with different
scene configurations.
"""
from collections import defaultdict, deque
from typing import Dict, List, Set, Tuple, Callable, Optional, Any
from dataclasses import dataclass, field

from .generic_state import GenericState
from .generic_actions import GENERIC_ACTIONS, try_generic_action, ActionError


@dataclass
class ScriptStep:
    """A single step in a script with action name and entity bindings."""
    action_name: str
    bindings: Dict[str, str]  # parameter_name -> entity_name
    
    def __repr__(self):
        bindings_str = ", ".join(f"{k}={v}" for k, v in self.bindings.items())
        return f"{self.action_name}({bindings_str})"


@dataclass
class RepairPath:
    """A path from an unknown state to a known state."""
    steps: List[ScriptStep]
    end_state: GenericState
    
    def __repr__(self):
        return f"RepairPath({len(self.steps)} steps -> {self.end_state})"


@dataclass
class RepairDiagnostics:
    """Diagnostics for repair path search."""
    reason: str
    searched_states: int
    max_depth: int
    max_paths: int
    applicable_actions: int


class GenericASMCompiler:
    """Compiles scripts with parameterized actions into state machines."""
    
    def __init__(self, actions: Dict[str, Callable] = None, state_projection: Callable[[GenericState], GenericState] = None):
        self.actions = actions or GENERIC_ACTIONS
        self.state_projection = state_projection or (lambda s: s)
        self.states: Dict[GenericState, int] = {}
        self.transitions: List[Tuple[int, ScriptStep, int]] = []
        self.action_success: Dict[str, List[GenericState]] = defaultdict(list)
        self.action_failure: Dict[str, List[GenericState]] = defaultdict(list)
        self.last_repair_diagnostics: Optional[RepairDiagnostics] = None
    
    def _intern(self, state: GenericState) -> int:
        """Intern a state, returning its unique ID."""
        key = self.state_projection(state)
        if key not in self.states:
            self.states[key] = len(self.states)
        return self.states[key]

    def _key(self, state: GenericState) -> GenericState:
        """Project a state for comparison purposes."""
        return self.state_projection(state)
    
    def execute_step(self, state: GenericState, step: ScriptStep) -> Tuple[bool, GenericState]:
        """Execute a single script step."""
        action = self.actions.get(step.action_name)
        if action is None:
            return False, state
        return try_generic_action(action, state, **step.bindings)
    
    def compile(
        self, 
        initial_state: GenericState, 
        script: List[ScriptStep], 
        max_iterations: int = 100
    ) -> "GenericASMCompiler":
        """Compile a script into a state machine.
        
        Runs the script repeatedly until:
        - We've seen all states before (cycle detected)
        - Or max_iterations reached
        
        Args:
            initial_state: Starting state
            script: List of ScriptStep objects
            max_iterations: Safety limit
        """
        state = initial_state
        iteration = 0
        
        while iteration < max_iterations:
            start_state = state
            
            for step in script:
                s_id = self._intern(state)
                
                ok, next_state = self.execute_step(state, step)
                if ok:
                    self.action_success[step.action_name].append(state)
                    t_id = self._intern(next_state)
                    self.transitions.append((s_id, step, t_id))
                    state = next_state
                else:
                    self.action_failure[step.action_name].append(state)
                    # Script failed - stop this iteration
                    break
            
            iteration += 1
            
            # Check if we've returned to a seen state (cycle complete)
            if state == start_state or state == initial_state:
                break
        
        return self
    
    def find_repair_paths(
        self,
        start_state: GenericState,
        known_states: Set[GenericState] = None,
        max_depth: int = 10,
        max_paths: int = 5,
        available_actions: List[ScriptStep] = None,
    ) -> List[RepairPath]:
        """Find multiple paths from an unknown state to known states.
        
        Args:
            start_state: The unknown state to repair from
            known_states: Set of known/valid states (defaults to compiled states)
            max_depth: Maximum path length to search
            max_paths: Maximum number of paths to return
            available_actions: Actions to try (defaults to all with generic bindings)
        
        Returns:
            List of RepairPath objects, sorted by length
        """
        if known_states is None:
            known_states = set(self.states.keys())
        else:
            known_states = {self._key(s) for s in known_states}
        
        if self._key(start_state) in known_states:
            self.last_repair_diagnostics = RepairDiagnostics(
                reason="Start state is already known.",
                searched_states=1,
                max_depth=max_depth,
                max_paths=max_paths,
                applicable_actions=0,
            )
            return [RepairPath(steps=[], end_state=start_state)]
        
        # If no actions specified, we need entity names from the state
        if available_actions is None:
            available_actions = self._generate_action_candidates(start_state)
        
        paths_found: List[RepairPath] = []
        visited: Dict[GenericState, int] = {self._key(start_state): 0}  # state -> shortest distance
        queue: deque = deque([(start_state, [])])
        applicable_actions = 0
        for step in available_actions:
            ok, _ = self.execute_step(start_state, step)
            if ok:
                applicable_actions += 1
        
        while queue and len(paths_found) < max_paths:
            state, path = queue.popleft()
            
            if len(path) >= max_depth:
                continue
            
            for step in available_actions:
                ok, next_state = self.execute_step(state, step)
                
                if not ok:
                    continue
                
                new_path = path + [step]
                
                if self._key(next_state) in known_states:
                    paths_found.append(RepairPath(
                        steps=new_path,
                        end_state=next_state
                    ))
                    # Don't stop - keep looking for more paths
                    continue
                
                # Only visit if we haven't seen this state or found a shorter path
                next_key = self._key(next_state)
                if next_key not in visited or visited[next_key] > len(new_path):
                    visited[next_key] = len(new_path)
                    queue.append((next_state, new_path))
        
        # Sort by path length
        paths_found.sort(key=lambda p: len(p.steps))
        if not paths_found:
            if applicable_actions == 0:
                reason = "No applicable actions from the start state."
            else:
                reason = f"No path to known states within depth {max_depth}."
            self.last_repair_diagnostics = RepairDiagnostics(
                reason=reason,
                searched_states=len(visited),
                max_depth=max_depth,
                max_paths=max_paths,
                applicable_actions=applicable_actions,
            )
        else:
            self.last_repair_diagnostics = RepairDiagnostics(
                reason="Found repair paths.",
                searched_states=len(visited),
                max_depth=max_depth,
                max_paths=max_paths,
                applicable_actions=applicable_actions,
            )
        return paths_found
    
    def _generate_action_candidates(self, state: GenericState) -> List[ScriptStep]:
        """Generate candidate actions based on entities in the state.
        
        This is a heuristic - it tries to create sensible action bindings
        based on entity properties.
        """
        candidates = []
        entities = state.entities()
        
        # Find entities by role
        actors = [name for name, props in entities.items() 
                  if "holding_count" in props or "capacity" in props]
        surfaces = [name for name, props in entities.items()
                    if "parts_unmachined" in props or "parts_machined" in props]
        machines = [name for name, props in entities.items()
                    if "machine_state" in props]
        doors = [name for name, props in entities.items()
                 if "door" in props]
        
        # Generate pick actions
        for actor in actors:
            for surface in surfaces:
                candidates.append(ScriptStep("pick_part", {"actor": actor, "source": surface}))
                candidates.append(ScriptStep("pick_machined_part", {"actor": actor, "source": surface}))
                candidates.append(ScriptStep("place_part", {"actor": actor, "target": surface}))
        
        # Generate door actions
        for actor in actors:
            for target in doors:
                candidates.append(ScriptStep("open_door", {"actor": actor, "target": target}))
                candidates.append(ScriptStep("close_door", {"actor": actor, "target": target}))
        
        # Generate machine actions
        for actor in actors:
            for machine in machines:
                candidates.append(ScriptStep("load_machine", {"actor": actor, "machine": machine}))
                candidates.append(ScriptStep("start_machine", {"actor": actor, "machine": machine}))
                candidates.append(ScriptStep("unload_machine", {"actor": actor, "machine": machine}))
        
        # Machine finishes (no actor needed)
        for machine in machines:
            candidates.append(ScriptStep("machine_finishes", {"machine": machine}))
        
        return candidates


def create_script(*steps: Tuple[str, Dict[str, str]]) -> List[ScriptStep]:
    """Helper to create a script from tuples.
    
    Usage:
        script = create_script(
            ("pick_part", {"actor": "robot", "source": "source_table"}),
            ("open_door", {"actor": "robot", "target": "machine"}),
            ...
        )
    """
    return [ScriptStep(action_name=name, bindings=bindings) 
            for name, bindings in steps]
