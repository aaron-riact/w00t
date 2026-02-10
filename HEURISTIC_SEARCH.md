# Repair Search Heuristics - Summary

## Problem
After uncommenting the checks in generic_actions.py, repair search was:
- Taking too long (5467 states searched)
- Not finding paths within depth limit
- Using blind BFS with no guidance

## Solution
Implemented **A* search with heuristics from the original user script**

## Key Insight
> "Are there any [heuristics] that can be established from the initial sequence provided by the user?"

**Yes!** The original script is the perfect heuristic. Actions that follow the script order should be tried first.

## Implementation

### 1. A* Search with Heuristic Scoring
```python
def _heuristic_score(self, action_seq):
    score = len(action_seq)  # Base cost
    
    # Strong bonus for matching script exactly
    for idx, (action_name, bindings) in enumerate(action_seq):
        if idx < len(hint) and action_name == hint[idx][0]:
            score -= 1  # Match!
            if bindings == hint[idx][1]:
                score -= 2  # Exact match!
        else:
            score += 10  # Heavy penalty for wrong action
    
    return score
```

### 2. Script-Guided Search
```python
compiler = create_shop_compiler(
    action_sequence_hint=[
        ("pick_part", {"actor": "robot", "source": "source_table"}),
        ("open_door", {"actor": "robot", "target": "machine"}),
        # ... original script actions
    ]
)
```

### 3. Additional Optimizations
- **State deduplication**: Track visited states with cost
- **Beam search** (optional): Limit to top N candidates
- **Binding validation**: Ensure entities map correctly

## Results

| Scenario | Before | After | Improvement |
|----------|--------|-------|-------------|
| Simple transfer | 5 states | 5 states | Same (already optimal) |
| Machine cycle | 5467 states (no path) | **16 states** (path found!) | **342x faster** |

## The Fix That Made It Work

The actual bug: demo didn't include `"machine"` in the `target` list for door operations!

```python
# ❌ Before:
entities = {
    "target": ["dest_table", "source_table"],  # Missing machine!
}

# ✓ After:
entities = {
    "target": ["dest_table", "source_table", "machine"],  # Can open machine door
}
```

Without this, the search couldn't generate the binding `open_door(actor=robot, target=machine)` which is essential for the machine cycle.

## Validation
- All 60 tests passing
- Machine cycle path found in 16 states
- Full path follows the hint exactly:
  1. pick_part → 2. open_door → 3. load_machine → 4. close_door → 
  5. start_machine → 6. machine_finishes → 7. open_door → 
  8. unload_machine → 9. place_part

## Key Takeaway

**The original user script is not just documentation - it's a powerful search heuristic.**

When repair is needed, the system asks: "What action sequence looks most like what the user originally wrote?" This massively prunes the search space and finds solutions that align with the user's intent.

This is the bridge between:
- **Imperative programming** (user writes scripts)
- **Declarative search** (system finds repair paths)

The user's script becomes the heuristic that guides the planner.
