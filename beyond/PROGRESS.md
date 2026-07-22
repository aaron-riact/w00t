# PROGRESS — Beyond CPN Engine

## Objective

Extend `beyond/larkify.py` with async transitions that encapsulate sub-nets of steps (move/prim/rewrite), with primitive-level journal recovery.

## Design Decisions

- **Option 1 (syntactic sugar flow compiler)** chosen for sequencing — auto-generates PC places so user never writes them.
- **Recovery model B (primitive-level, with intent/done, Questions)** chosen.
- Keep the existing `SubNet` + `Transition` + `run_loop` engine; async transitions extend it.
- `Reserve`/`Release` primitives are unnecessary because resource arcs are just consume/produce of token places.
- The vices flow (`workcell/cells/vices.py`) is the long-term target; start with `one_cycle` from `workcell/cells/demo.py` as the first example.

## Phases

### Phase 1 — Engine extraction + AsyncTransition core
- Extract `beyond/engine.py` from `larkify.py` — core classes (Place, Token, Transition, SubNet) into a clean importable module.
- Build `beyond/async_transition.py` — `AsyncTransition` class with internal step runner, PC place auto-generation for move/rewrite, input/output wiring.
- Build `beyond/primitives.py` — `PrimStep` with duration, timer, fault-on-timeout.
- Write `one_cycle` as a Python-API async transition (testable before grammar).

### Phase 2 — Journal + recovery
- Build `beyond/journal.py` — `JEntry`, `recover()`, `Question` generation.
- Wire recovery into async transition's step runner.

### Phase 3 — Grammar extension
- Extend Lark grammar in `larkify.py` for `async transition { steps [...] }`.

### Phase 4 — Checker + oracle integration
- Wire checker and oracle from `dsl/` to work with the new engine.
- Integration tests for the full stack.

## Quick Reference

| File | Purpose |
|---|---|
| `beyond/engine.py` | Core CPN classes (Place, Token, Transition, SubNet) |
| `beyond/async_transition.py` | AsyncTransition — fires, runs internal steps, completes/faults |
| `beyond/primitives.py` | PrimStep — duration-based action with timer |
| `beyond/journal.py` | Journal entries, recovery, Question generation |
| `beyond/larkify.py` | Lark grammar, transformer — extended for async syntax |
| `dsl/workcell/demo.py` | `one_cycle` flow — first example to port |
| `dsl/workcell/kernel.py` | Step types (Move, Prim, Rewrite) — models to follow |
| `dsl/workcell/sim.py` | Journal entry format — reference for recovery |
| `dsl/workcell/recovery.py` | `recover()` logic, `Question` — template for recovery |
| `dsl/workcell/check.py` | Static checker patterns — reference for future oracle |
