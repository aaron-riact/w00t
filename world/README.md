# world

Virtual torque-station world model and CLIPS-based controllers.

## World model (`__init__.py`)

A `World` holding two CNC vises (`vA`, `vB`), a station, a source of
raw parts, an output bin, and a robot arm with a fork (carries vises)
and two grippers (carry parts).  State transitions happen through
primitives: `MoveTo`, `PickPart`, `PlacePart`, `PickVise`, `PlaceVise`,
`Process`, etc.  Each validates invariants (capacity, position, state).

## Controllers

Three approaches drive the world model via CLIPS production rules.

### 1. Goal-based (`clips_rules.clp`)

`clips_controller.run_demo()` — rules assert sub-goals
(`DO_FETCH_VISE`, `DO_PICK_PART`, …) that the runner unpacks into
primitive steps.  Splits pick/place into approach/grasp/retreat phases.

### 2. Simple phase-based (`simple_rules.clp`)

`clips_controller.run_simple_demo()` — a phase-tracking rule set
(`FETCH_VISE` → `LOAD_PART` → `RUN_CNC` → …) that emits one primitive
per cycle.  Cleaner than the goal-based approach but still operates on
individual `MoveTo`/`PickPart`/etc. primitives.

```
python -c "from world.clips_controller import run_simple_demo; run_simple_demo(2)"
```

### 3. Compound-action (`ts.clp` + `executor.py`)

`python -m world.ts_main` — CLIPS rules assert high-level compound
actions (`FetchVise`, `LoadRaw`, `Shuttle`, `Extract`, `LoadSemi`,
`Process`, `Output`, `ReturnVise`).  The executor expands each
compound action into a primitive script, dynamically picking the free
gripper.  Mirrors the petri net
(`petri/scenarios/torquestation_condensed.yaml`) transition for
transition — including the `!holding` guard on `do_machine` and the
two-branch guard on `unload_V2`.

```
python -m world.ts_main --parts=3
python -m world.ts_main --parts=2 --no-trace
```
