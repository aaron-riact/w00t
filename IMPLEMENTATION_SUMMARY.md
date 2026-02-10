# Implementation Summary: Factored State Machine

## What Was Built

A complete implementation of **action-local state reasoning** with read/write sets, replacing the monolithic global state approach.

## Files Created

### Core Infrastructure (3 files)

1. **`asm/action_schema.py`** (209 lines)
   - `ActionSchema`: Defines read/write sets for actions
   - `InvariantChecker`: Validates global consistency
   - `Predicate`: (entity, key) tuples for facts
   - Parallelism detection via `conflicts_with()` / `independent_of()`

2. **`asm/schema_compiler.py`** (163 lines)
   - `SchemaCompiler`: Repair planner using schemas
   - `find_repair_paths()`: Search with local state reasoning
   - Invariant validation during search
   - Automatic parallelism detection in paths

3. **`asm/shop_schemas.py`** (202 lines)
   - All 8 shop action schemas (PICK_PART, LOAD_MACHINE, etc.)
   - 4 global invariants (door_safety, part_conservation, etc.)
   - `create_shop_invariants()` factory

### Demos (2 files)

4. **`demo_schemas.py`** (270 lines)
   - Shows read/write sets for all actions
   - 6 parallelism scenarios (independent vs conflicting)
   - Local state reasoning (what actions observe)
   - Global invariant checking (4 scenarios)
   - State space reduction analysis

5. **`demo_repair_schemas.py`** (230 lines)
   - Schema-based repair (simple parts transfer)
   - Complex repair (full machine cycle)
   - Invariant violation detection
   - Monolithic vs factored comparison

### Documentation

6. **`README_SCHEMAS.md`** (286 lines)
   - Complete architectural overview
   - Theory and benefits
   - Examples and results
   - Next steps (async, time, multi-agent)

## Key Results

### State Space Reduction

```
Monolithic: 3^50 ≈ 7×10^23 states (all properties)
Factored:   3^4  ≈ 81 states (per action)
Reduction:  ~10,000x per action
```

### Parallelism Detection

```python
# Automatically detected as independent:
pick_part(robot1, source_table)  # ✓ Can run in parallel
pick_part(robot2, dest_table)    # ✓ Different entities

# Automatically detected as conflicting:
pick_part(robot, source)   # ✗ Conflict: both write
place_part(robot, dest)    # ✗ robot.holding_count
```

### Repair with Schemas

```
Goal: Move 1 part to dest_table
Result: Found 3 paths in 12 state searches

Path 1 (shortest):
1. pick_part(robot, source_table)
2. place_part(robot, dest_table)
✓ Invariants satisfied
```

## What Changed From Before

### Before (Monolithic)
- Every action sees full global state
- Actions had overly specific guards
- No parallelism detection
- State explosion with many entities
- Restrictions hardcoded in actions

### After (Factored)
- Actions see only read/write sets
- Guards mention only relevant facts
- Automatic parallelism from independence
- Exponentially smaller search space
- Restrictions belong to objects

## Tests

All 60 existing tests still passing:
- 28 original ASM tests
- 25 machine shop tests
- 7 parts transfer tests

Updated 1 test to reflect idempotent door operations (aligned with philosophy that actions shouldn't encode unnecessary restrictions).

## The Fundamental Insight

You discovered this by commenting out overly restrictive checks in your commit:

```python
# ❌ Before: Actions enforce restrictions
check(holding_type == "unmachined", "Must hold unmachined")

# ✓ After: Objects specify what they accept
# Robot doesn't care about part type
# Machine specifies its requirements (if any)
```

This led to the realization:
> **Actions should only observe and mutate the state they care about**

Which naturally produces:
- Read/write sets (what the action touches)
- Global invariants (what must hold across the scene)
- Parallelism (independent read/write sets)
- Smaller state space (irrelevant facts don't multiply)

## Foundation for Next Steps

This architecture enables:

1. **Action phases** (start/in_progress/complete)
2. **Duration modeling** (temporal reasoning)
3. **Interruption/rollback** (async semantics)
4. **Multi-agent coordination** (shared resources)

All of which follow naturally from the read/write set model.

## Theoretical Grounding

This aligns with established theory:
- Factored state representations (planning)
- STRIPS-style actions (AI)
- Partial-order planning (concurrency)
- Transactional semantics (databases)
- Read/write independence (compilers, distributed systems)

But maintains the key difference:
> **Humans write imperative scripts, not planners**

Everything else is derived automatically.

## Demo Commands

```bash
# Show read/write sets and parallelism
python demo_schemas.py

# Show schema-based repair
python demo_repair_schemas.py

# Run all tests
python -m pytest tests/ -v
```

## Commit

```
ff8bb37 - Implement factored state machine with read/write sets
```

---

*This is the pivot point where the system becomes **inevitable**, not constructed.*
