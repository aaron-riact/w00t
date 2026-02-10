# Factored State Machine with Read/Write Sets

A principled approach to converting imperative scripts into state machines using **action-local state reasoning** instead of monolithic global state.

## The Core Insight

Instead of this:
```
Every action sees and reasons about the entire global state
```

We do this:
```
Each action declares what it READS and what it WRITES
Global invariants ensure consistency without polluting action logic
```

## Why This Matters

### 1. **Exponentially Smaller State Space**

**Monolithic approach:**
- State = all entities × all properties × all values
- Example: 10 entities, 5 properties, 3 values = 3^50 ≈ 7×10^23 states

**Factored approach:**
- State per action = only relevant predicates
- Example: `pick_part` reads 4 facts → 3^4 = 81 relevant states
- **Reduction: ~10,000x per action**

### 2. **Natural Parallelism Detection**

Two actions can run in parallel if their read/write sets don't conflict:

```python
# These are independent (different entities):
pick_part(robot1, source_table)  # reads/writes robot1, source_table
pick_part(robot2, dest_table)    # reads/writes robot2, dest_table

# These conflict (same robot):
pick_part(robot, source_table)   # writes robot.holding_count
place_part(robot, dest_table)    # reads robot.holding_count
```

### 3. **Actions Are Generic**

Restrictions belong to **objects**, not actions:

```python
# ❌ Bad: Action enforces specific part types
def load_machine(state, actor, machine):
    check(holding_type == "unmachined", "Must hold unmachined part")

# ✓ Good: Object specifies what it accepts
machine = {
    "accepts": ["unmachined", "raw"],  # Machine's attribute
    ...
}
```

### 4. **Better Guard Inference**

Guards automatically mention only what the action actually reads:

```python
# Action reads: robot.holding_count, source.parts_unmachined
# Guard will only mention these facts
# Irrelevant facts (camera position, NPC health) are invisible
```

## Architecture

### Three Layers

```
┌─────────────────────────────────────────┐
│  Layer 1: Action Schemas                │
│  - Declare reads/writes per action      │
│  - Execute with local state only        │
└─────────────────────────────────────────┘
                  ↓
┌─────────────────────────────────────────┐
│  Layer 2: Global Invariants             │
│  - Check consistency across entities    │
│  - Validate after action sequences      │
└─────────────────────────────────────────┘
                  ↓
┌─────────────────────────────────────────┐
│  Layer 3: Repair/Planning               │
│  - Search with factored state           │
│  - Prune based on invariants            │
│  - Detect parallelism                   │
└─────────────────────────────────────────┘
```

### Action Schema Example

```python
PICK_PART = ActionSchema(
    name="pick_part",
    func=pick_part,
    reads={
        ("actor", "holding_count"),
        ("actor", "capacity"),
        ("source", "parts_unmachined"),
    },
    writes={
        ("actor", "holding_count"),
        ("actor", "holding_type"),
        ("source", "parts_unmachined"),
    },
    params=("actor", "source")
)
```

### Global Invariant Example

```python
def door_safety(state: GenericState) -> bool:
    """Machine cannot run with door open."""
    machine_state = state.get("machine", "machine_state")
    door_state = state.get("machine", "door")
    if machine_state == "running" and door_state == "open":
        return False
    return True
```

## Key Files

### Core Infrastructure

- **`asm/action_schema.py`**: ActionSchema, InvariantChecker
- **`asm/generic_state.py`**: GenericState (hashable dict-of-dicts)
- **`asm/generic_actions.py`**: Generic action implementations

### Domain-Specific

- **`asm/shop_schemas.py`**: Machine shop action schemas + invariants
- **`asm/schema_compiler.py`**: Repair planner using schemas

### Demos

- **`demo_schemas.py`**: Read/write sets, parallelism analysis, invariants
- **`demo_repair_schemas.py`**: Schema-based repair with factored state

## Running the Demos

```bash
# Show read/write sets and parallelism detection
python demo_schemas.py

# Show schema-based repair
python demo_repair_schemas.py
```

## Results

### Demo: Parallelism Detection

```
Two robots picking from different tables
  Action 1: pick_part(robot1, source_table)
    Reads:  [('robot1', 'holding_count'), ('source_table', 'parts_unmachined')]
    Writes: [('robot1', 'holding_count'), ('source_table', 'parts_unmachined')]
  Action 2: pick_part(robot2, dest_table)
    Reads:  [('robot2', 'holding_count'), ('dest_table', 'parts_unmachined')]
    Writes: [('robot2', 'holding_count'), ('dest_table', 'parts_unmachined')]
  ✓ INDEPENDENT - Can run in parallel
```

### Demo: State Space Reduction

```
Monolithic: ~3^15 = 14 million states
Factored:   ~3^4  = 81 states per action
Reduction:  ~170,000x
```

### Demo: Repair with Local State

```
Goal: dest_table has at least 1 unmachined part

--- Path 1 ---
1. pick_part(actor=robot, source=source_table)
2. place_part(actor=robot, target=dest_table)
Invariants satisfied: True
Searched states: 12
```

## What You've Achieved

✅ **Actions reason about local state only** (read/write sets)
✅ **Global invariants** ensure consistency without polluting actions
✅ **Parallelism** automatically detected from read/write independence
✅ **State space** exponentially smaller (factored representation)
✅ **Actions are generic** - restrictions belong to objects
✅ **Foundation ready** for async/time extensions

## Next Steps (From the Chat)

### 1. Action Phases for Async

```python
class ActionPhase:
    start: ReadSet        # What's needed to start
    in_progress: Effects  # Partial effects
    complete: WriteSet    # Final effects
```

### 2. Duration Modeling

```python
@dataclass
class ActionSchema:
    duration: float  # Time to complete
    interruptible: bool
```

### 3. Concurrency with Time

```python
# Two actions can overlap if:
# - start/in_progress phases don't conflict
# - completion times are staggered
```

### 4. Multi-Agent Coordination

```python
# Detect resource contention
# Generate synchronization points
# Handle partial completion and rollback
```

## Theory Connections

This approach aligns with known theory:

- **Factored state representations** (planning)
- **STRIPS-style action models** (AI planning)
- **Partial-order planning** (concurrency)
- **Transactional semantics** (databases)
- **Read/write independence** (compilers, distributed systems)

The key difference: **humans write imperative scripts**, not planners. Everything else is derived.

## The Pivot Point

Your original commit showed the problem:
```python
# ❌ Actions were too restrictive
check(holding_type == "unmachined", "Must hold unmachined part")
```

Now it's clean:
```python
# ✓ Robot doesn't care about part type
# Machine specifies what it accepts (if needed)
# Actions declare what they observe/mutate
```

This is the **correct abstraction** that makes everything else natural:
- Guards become minimal
- State space explodes less
- Parallelism emerges naturally
- Async is the next logical step

---

*"This is the point where the system starts to feel **inevitable**, not constructed."*
