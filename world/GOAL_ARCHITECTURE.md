# Goal-Based CLIPS Architecture for Torque Station

## Objective

Build a formalism-agnostic physical world model and prototype a CLIPS controller against it to drive a two-vise torque-station workflow (vA→bay1 for RAW→SEMI, vB→bay2 for SEMI→DONE).

## Architecture

### Design Decisions

- **Goal-based architecture**: persistent `(goal ...)` facts replace phase-based approach. High-salience decision rules assert a goal; lower-salience execution rules pattern-match on it and emit one `(do ...)` action per cycle. Goals persist across `env.reset()` via Python-side capture/re-assertion.
- Each vise has a **designated CNC bay**: vA→bay1 (RAW→SEMI), vB→bay2 (SEMI→DONE). PlaceVise at CNC auto-selects.
- PROCESS fires **only once per goal** — done rules check that no processable part remains in either bay.
- Arm can carry parts in grippers independently of the fork (vise pick/place rules must not require grippers empty).

### Decision Priority (highest→lowest)

| Salience | Task | Condition |
|----------|------|-----------|
| 70 | OUTPUT | g1 holds DONE part |
| 60 | EXTRACT | vise at station has SEMI (vA) or DONE (any), g1 empty |
| 55 | PLACE_SEMI | g1/g2 holds SEMI, vB at station empty |
| 50 | PROCESS | bay1 has RAW or bay2 has SEMI |
| 40 | RETURN | station empty, CNC bay has vise with SEMI/DONE |
| 30 | SHUTTLE | vise at station has part, its bay free |
| 20 | LOAD_RAW | vA at station empty, source not empty |
| 15 | FETCH_VB | station empty, g1 holds SEMI, bay2 occupied |
| 10 | FETCH_VISE | station empty, any CNC bay occupied |
| 5 | FREE_STATION | empty vise at station, its bay free |

### Execution Cycle

Each cycle:
1. Reset CLIPS environment
2. Re-assert world facts from Python model
3. Re-assert surviving goals from previous cycle
4. Run CLIPS inference (decide → execute → one `do` fact)
5. Collect surviving goals for next cycle
6. Parse and execute the `do` action via `step(w, action)`

### Data Model

- `World`: cnc (CNC), station (Vise|None), source ([Part]), output ([Part]), arm (Arm)
- `Arm`: position, state, fork (Vise|None), gripper1, gripper2 (Part|None)
- `CNC`: machining (bool), bay1, bay2 (Vise|None)
- `Vise`: id, part (Part|None), designated_bay property (vA→bay1, vB→bay2)
- `Part`: id, state (RAW|SEMI|DONE)
- `PickVise.id`: optional field to pick a specific vise

### Key Rules

- Decision rules fire only when `(not (goal))` — all goals must be resolved before new ones
- Execution rules match on a specific `(goal (task ...))` + arm/world state
- `-done` rules at salience 5 retract the goal when the task is complete
- `(do)` facts are ephemeral — asserted by CLIPS, consumed by Python (one per cycle)
- Parts are named `part1`, `part2` (not `raw1`)
- Trace columns: `vA.part` and `vB.part` show each vise's part with state

### Files

- `world/__init__.py`: world model dataclasses + `step()`
- `world/clips_rules.clp`: goal-based CLIPS rules (decision + execution for 10 tasks)
- `world/clips_controller.py`: Python bridge with goal persistence and trace display
- `tests/test_world.py`: unit tests

## Work State

### Completed
- World model with all actions (MoveTo, PickPart, PlacePart, PickSource, PlaceOutput, PickVise, PlaceVise, Process)
- CLIPS rule templates matching the model
- Goal-based decision rules with salience ordering
- Execution rules for all 10 tasks
- Goal persistence across reset cycles
- Trace display with vA.part/vB.part and station columns
- 1-part flow works end-to-end (33 steps)

### Known Issues
- 2+ part pipeline oscillates after second output: FREE_STATION → FETCH_VISE loop
- `decide-load-raw` needs arm-empty guard to prevent firing when g1 holds SEMI part
- `free-move-to-station` rule missing for when arm is at OUTPUT after PlaceOutput
