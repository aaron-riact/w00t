"""Schema-aware compiler that uses read/write sets for repair.

This compiler:
1. Uses action schemas to reason about local state only
2. Validates global invariants after action sequences
3. Detects potential parallelism opportunities
4. Prunes search space using factored state representation
5. Uses heuristics from original script to guide search
"""
from typing import List, Dict, Any, Set, Tuple, Optional, Callable, Union
from dataclasses import dataclass, field
from collections import deque
import heapq

from .generic_state import GenericState
from .action_schema import ActionSchema, InvariantChecker, Predicate
from .shop_schemas import ALL_SCHEMAS, create_shop_invariants


@dataclass
class RepairPath:
    """A sequence of actions that repairs the state."""
    actions: List[Tuple[str, Dict[str, str]]]  # [(action_name, bindings), ...]
    final_state: GenericState
    invariants_satisfied: bool = True
    parallel_groups: List[List[int]] = field(default_factory=list)  # Which actions can run in parallel
    
    def __str__(self):
        result = []
        for i, (action_name, bindings) in enumerate(self.actions):
            result.append(f"{i+1}. {action_name}({', '.join(f'{k}={v}' for k, v in bindings.items())})")
        return "\n".join(result)


@dataclass
class RepairDiagnostics:
    """Information about why repair failed or succeeded."""
    success: bool
    paths: List[RepairPath] = field(default_factory=list)
    searched_states: int = 0
    max_depth_reached: int = 0
    reason: str = ""
    invariant_violations: List[str] = field(default_factory=list)


class SchemaCompiler:
    """Compiler that uses action schemas for local state reasoning."""
    
    def __init__(self, 
                 schemas: Dict[str, ActionSchema],
                 invariants: Optional[InvariantChecker] = None,
                 action_sequence_hint: Optional[List[Tuple[str, Dict[str, str]]]] = None):
        """Initialize compiler with action schemas and global invariants.
        
        Args:
            schemas: Map of action_name -> ActionSchema
            invariants: Global invariant checker (optional)
            action_sequence_hint: Original script sequence to use as search heuristic
        """
        self.schemas = schemas
        self.invariants = invariants or InvariantChecker()
        self.action_sequence_hint = action_sequence_hint or []
        self._build_action_order_map()
    
    def _build_action_order_map(self):
        """Build a map of action names to their typical position in the sequence.
        
        This creates a heuristic: actions that appear earlier in the original
        script are preferred during search.
        """
        self.action_order = {}
        self.action_with_bindings = {}  # Store full (action, bindings) for better matching
        for idx, (action_name, bindings) in enumerate(self.action_sequence_hint):
            if action_name not in self.action_order:
                # First occurrence gets priority
                self.action_order[action_name] = idx
            # Store the expected bindings at this position
            self.action_with_bindings[idx] = (action_name, bindings)
    
    def _heuristic_score(self, action_seq: List[Tuple[str, Dict[str, str]]]) -> float:
        """Compute heuristic score for an action sequence.
        
        Lower is better. Strongly prefers sequences that follow the original script order.
        """
        if not self.action_order:
            return len(action_seq)  # Just use depth if no hint
        
        score = len(action_seq)  # Base cost (path length)
        
        # Check how closely we're following the hint
        exact_match_bonus = 0
        for idx, (action_name, bindings) in enumerate(action_seq):
            if idx < len(self.action_sequence_hint):
                expected_action, expected_bindings = self.action_sequence_hint[idx]
                
                if action_name == expected_action:
                    # Action name matches!
                    exact_match_bonus += 1
                    
                    # Check if bindings also match
                    if bindings == expected_bindings:
                        exact_match_bonus += 2  # Strong bonus for exact match
                else:
                    # Wrong action at this position - heavy penalty
                    score += 10
            else:
                # Beyond hint length
                score += 2
        
        # Apply bonus for matching
        score -= exact_match_bonus
        
        return max(score, 0.1)  # Never go negative
    
    def find_repair_paths(self,
                         initial_state: GenericState,
                         goal_check: Callable[[GenericState], bool],
                         available_entities: Dict[str, Any],
                         max_depth: int = 10,
                         max_paths: int = 5,
                         beam_width: Optional[int] = None) -> RepairDiagnostics:
        """Find repair paths using schema-based search.
        
        This uses local state reasoning:
        - Only projects states onto action-relevant predicates
        - Prunes based on read/write sets
        - Validates global invariants
        - Uses A* with heuristic from original script
        
        Args:
            initial_state: Starting state
            goal_check: Function that returns True if state satisfies goal
            available_entities: Map of parameter names to possible entity names
                               e.g., {"actor": ["robot"], "source": ["table1", "table2"]}
            max_depth: Maximum search depth
            max_paths: Maximum number of paths to return
            beam_width: If set, only keep top N candidates (beam search)
        
        Returns:
            RepairDiagnostics with found paths and search stats
        """
        paths_found = []
        visited = {}  # state hash -> best cost seen
        
        # Use A* search with heuristic if we have an action sequence hint
        # Priority queue: (priority, counter, state, action_sequence, depth)
        counter = 0  # For tie-breaking
        initial_priority = self._heuristic_score([])
        heap = [(initial_priority, counter, initial_state, [], 0)]
        searched_states = 0
        max_depth_reached = 0
        
        while heap and len(paths_found) < max_paths:
            # Beam search: only keep top beam_width candidates
            if beam_width and len(heap) > beam_width:
                heap = heapq.nsmallest(beam_width, heap)
                heapq.heapify(heap)
            
            priority, _, state, action_seq, depth = heapq.heappop(heap)
            counter += 1
            searched_states += 1
            max_depth_reached = max(max_depth_reached, depth)
            
            # State deduplication: skip if we've seen this state with equal or better cost
            state_hash = hash(state)
            if state_hash in visited and visited[state_hash] <= priority:
                continue
            visited[state_hash] = priority
            
            # Check goal
            if goal_check(state):
                # Validate invariants
                valid, violations = self.invariants.check_all(state)
                path = RepairPath(
                    actions=action_seq,
                    final_state=state,
                    invariants_satisfied=valid
                )
                # Detect parallelism
                path.parallel_groups = self._detect_parallelism(action_seq)
                paths_found.append(path)
                continue
            
            # Max depth check
            if depth >= max_depth:
                continue
            
            # Generate successor states using schemas
            for action_name, schema in self.schemas.items():
                # Generate all possible parameter bindings
                for bindings in self._generate_bindings(schema, available_entities):
                    try:
                        # Execute action (it will check its own preconditions)
                        new_state = schema.func(state, **bindings)
                        
                        # Check global invariants (early pruning)
                        if not self.invariants.validate(new_state):
                            continue
                        
                        # Add to priority queue with heuristic score
                        new_seq = action_seq + [(action_name, bindings)]
                        new_priority = self._heuristic_score(new_seq)
                        heapq.heappush(heap, (new_priority, counter, new_state, new_seq, depth + 1))
                        counter += 1
                        
                    except Exception:
                        # Action preconditions not met
                        continue
        
        # Build diagnostics
        if paths_found:
            return RepairDiagnostics(
                success=True,
                paths=paths_found,
                searched_states=searched_states,
                max_depth_reached=max_depth_reached,
                reason=f"Found {len(paths_found)} repair path(s)"
            )
        else:
            return RepairDiagnostics(
                success=False,
                searched_states=searched_states,
                max_depth_reached=max_depth_reached,
                reason="No repair path found within depth limit"
            )
    
    def _generate_bindings(self, 
                          schema: ActionSchema,
                          available_entities: Dict[str, List[str]]) -> List[Dict[str, str]]:
        """Generate all possible parameter bindings for an action.
        
        Args:
            schema: Action schema
            available_entities: Map of param_name -> [entity1, entity2, ...]
        
        Returns:
            List of binding dictionaries
        """
        if not schema.params:
            return [{}]
        
        # Recursive generation of all combinations
        def generate_recursive(params: List[str], current: Dict[str, str]) -> List[Dict[str, str]]:
            if not params:
                return [current]
            
            param = params[0]
            rest = params[1:]
            
            if param not in available_entities:
                return []
            
            results = []
            for entity in available_entities[param]:
                new_binding = {**current, param: entity}
                results.extend(generate_recursive(rest, new_binding))
            
            return results
        
        return generate_recursive(list(schema.params), {})
    
    def _detect_parallelism(self, action_seq: List[Tuple[str, Dict[str, str]]]) -> List[List[int]]:
        """Detect which actions in a sequence could run in parallel.
        
        Returns groups of action indices that don't conflict.
        
        Args:
            action_seq: Sequence of (action_name, bindings) tuples
        
        Returns:
            List of groups, where each group is a list of action indices
            that could potentially execute in parallel
        """
        n = len(action_seq)
        if n < 2:
            return []
        
        # Build dependency graph
        groups = []
        independent_pairs = []
        
        for i in range(n):
            for j in range(i + 1, n):
                name1, bindings1 = action_seq[i]
                name2, bindings2 = action_seq[j]
                schema1 = self.schemas[name1]
                schema2 = self.schemas[name2]
                
                if schema1.independent_of(schema2, bindings1, bindings2):
                    independent_pairs.append((i, j))
        
        # Find maximal independent sets (simplified - just find pairs for now)
        return [[i, j] for i, j in independent_pairs]


def create_shop_compiler(action_sequence_hint: Optional[List[Tuple[str, Dict[str, str]]]] = None) -> SchemaCompiler:
    """Create a compiler for the machine shop domain.
    
    Args:
        action_sequence_hint: Optional original script sequence to guide search
    """
    return SchemaCompiler(
        schemas=ALL_SCHEMAS,
        invariants=create_shop_invariants(),
        action_sequence_hint=action_sequence_hint
    )
