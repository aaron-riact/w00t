"""ASM Compiler - converts imperative scripts to abstract state machines."""
from collections import defaultdict, deque
from typing import Dict, List, Set, Tuple, Callable, Optional, Any

from .states import AbstractState
from .actions import ACTIONS


def try_action(action: Callable, state: AbstractState) -> Tuple[bool, AbstractState]:
    """Try to execute an action, returning (success, result_state)."""
    try:
        next_state = action(state)
        return True, next_state
    except AssertionError:
        return False, state


class ASMCompiler:
    """Compiles imperative scripts into abstract state machines."""
    
    def __init__(self):
        self.states: Dict[AbstractState, int] = {}
        self.transitions: List[Tuple[int, str, int]] = []
        self.action_pre_states: Dict[str, List[AbstractState]] = defaultdict(list)
        self.action_success: Dict[str, List[AbstractState]] = defaultdict(list)
        self.action_failure: Dict[str, List[AbstractState]] = defaultdict(list)
        self.guards: Dict[str, Dict[str, Any]] = {}
    
    def _intern(self, state: AbstractState) -> int:
        """Intern a state, returning its unique ID."""
        if state not in self.states:
            self.states[state] = len(self.states)
        return self.states[state]
    
    def infer_asm(self, initial_state: AbstractState, script: List[Tuple[str, Callable]], iterations: int = 2):
        """Execute script and extract the state machine.
        
        Args:
            initial_state: Starting abstract state
            script: List of (action_name, action_fn) tuples
            iterations: Number of times to run the script (to detect cycles)
        """
        state = initial_state
        
        for _ in range(iterations):
            for name, action in script:
                s_id = self._intern(state)
                self.action_pre_states[name].append(state)
                
                ok, next_state = try_action(action, state)
                if ok:
                    self.action_success[name].append(state)
                    t_id = self._intern(next_state)
                    self.transitions.append((s_id, name, t_id))
                    state = next_state
                else:
                    self.action_failure[name].append(state)
    
    def explore_failures(self):
        """Try all actions from all known states to collect failure examples.
        
        This is crucial for deriving discriminative guards - we need to know
        which states cause actions to fail, not just which states they succeed in.
        """
        for state in list(self.states.keys()):
            for name, action in ACTIONS.items():
                ok, _ = try_action(action, state)
                if not ok:
                    self.action_failure[name].append(state)
    
    def derive_discriminative_guards(self) -> Dict[str, Dict[str, Any]]:
        """Derive guards by finding conditions that discriminate success from failure.
        
        A condition is part of the guard only if:
        - It has a constant value across all successful states
        - That value does NOT appear in any failure states
        
        This gives us the minimal necessary preconditions.
        """
        guards = {}
        
        for action, good_states in self.action_success.items():
            if not good_states:
                continue
                
            bad_states = self.action_failure.get(action, [])
            guard = {}
            
            fields = good_states[0].__dataclass_fields__.keys()
            
            for field in fields:
                good_vals = {getattr(s, field) for s in good_states}
                bad_vals = {getattr(s, field) for s in bad_states}
                
                # Only include if constant in successes AND not in failures
                if len(good_vals) == 1:
                    val = next(iter(good_vals))
                    if val not in bad_vals:
                        guard[field] = val
            
            guards[action] = guard
        
        self.guards = guards
        return guards
    
    def compile(self, initial_state: AbstractState, script: List[Tuple[str, Callable]], iterations: int = 2):
        """Full compilation: infer ASM, explore failures, derive guards."""
        self.infer_asm(initial_state, script, iterations)
        self.explore_failures()
        self.derive_discriminative_guards()
        return self


def guard_holds(state: AbstractState, guard: Dict[str, Any]) -> bool:
    """Check if all guard conditions are satisfied by the state."""
    return all(getattr(state, k) == v for k, v in guard.items())


def find_path_to_known(
    start_state: AbstractState,
    known_states: Set[AbstractState],
    max_depth: int = 6
) -> Optional[List[str]]:
    """BFS to find a sequence of actions leading to a known state.
    
    Used for "repair" when the system finds itself in an unknown state.
    """
    visited = {start_state}
    queue = deque([(start_state, [])])
    
    while queue:
        state, path = queue.popleft()
        
        if state in known_states:
            return path
        
        if len(path) >= max_depth:
            continue
        
        for action_name, action in ACTIONS.items():
            success, next_state = try_action(action, state)
            if success and next_state not in visited:
                visited.add(next_state)
                queue.append((next_state, path + [action_name]))
    
    return None
