# Goal-based scheduler

Part state in the goal nets is a per-scenario convention: parts carry a
`state` attribute (`raw` / `semi` / `done`) on their token `data`.  Raw
stock enters as `state: raw`; `do_machine` advances the attribute through
a transition table on its output arc —

```yaml
produce:
  - {place: machine_v1,
     pack: {vise: vise1, part: {ref: part1, state: {raw: semi, semi: done, done: done}}}}
```

— and conditions query it with `?place.part.state=<value>`.  The engine
treats `state` as any other attribute: it never interprets the values,
so the vocabulary is entirely the scenario's.  The `done: done` row makes
re-processing a finished part idempotent (previously the `donepart:
[semipart, donepart]` pack fallback).

The torquestation choreography was originally enforced by conditions that
had drifted into "must be true at any time" global predicates
(`holding, !gripper_free`, `?!machine_v1.part.state=semi`, `!source`,
`?!station.part`).  Every transition encoded "is this the right moment for
me to fire?" — a scheduling decision dressed up as a resource check.

The fix: **split the two questions a transition asks.**

- **Conditions** answer *can I?* — the physical envelope.  What the robot
  and machine can physically do in the current state, allowing every sane
  possibility.
- **Goals** (a decision table in the net) answer *should I?* — which
  tending move the robot performs next, filtering the enabled set down to
  normal machine tending.

`petri/scenarios/torquestation_goals.yaml` is the reference net.

## The two layers

### Conditions: physical envelope

`unload_V1`/`unload_V2` — the vise can leave the CNC whenever the station is
free (`!station`).  `pick` — a raw part can enter any empty vise at the
station (`?station.vise, ?!station.part`).  `load` — a vise at the station
can move into its free spindle (`?station.vise=V1, ?!machine_v1.vise=V1 |
…`).  `pick_part` — any part can be lifted off a vise.  `place_held`/
`place_done` — a held part can be placed.  `do_machine` — the CNC cuts
whenever both spindles hold a vise.

No strategic cross-lane predicates survive here.

### Goals: the decision table

The `goals:` block is a priority-ordered list of rules, each a global
predicate (`when`) producing a goal value:

```yaml
goals:
  - when: "?machine_v2.part.state=done, !station | ?station.part.state=done, ?station.vise=V2, gripper_free | ?holding.part.state=done"
    goal: V2_OUT
  - when: "?holding.part.state=semi, ?station.vise=V2, ?!station.part | …"
    goal: V2_IN
  - …
```

- The table is consulted **only while no goal is active**; the first
  matching rule wins.
- A latched goal **expires when its own rule's `when` stops holding**
  (trigger-expiry), so the next state re-derives the goal.
- A transition gates on the active goal with the `@goal VALUE` term:
  `condition: "!station, @goal EXTRACT"`.  Multiple goals may gate one
  transition (an OR of `@goal` terms).
- `set_goal_override(True)` lifts every `@goal` gate (modelled on
  `set_manual_resource`) — conditions reduce to their physical checks.
  The decision table is still consulted and the latched goal is still
  reported; only enforcement is skipped.  In the UI, click the goal label
  to toggle it; `python -m petri --no-goals` starts with it on.  It
  persists across scenario resets (like the scheduler choice).

### Global predicates used by goal rules

Rules may only inspect *places*, never binding variables.  Terms:

- `place` / `!place` — place has / lacks any token.
- `?place.role` / `?!place.role` — any / no token in `place` carries a part
  under `role`.
- `?place.role=ID` / `?!place.role=ID` — the part under `role` is / is not a
  specific resource (`?station.vise=V1`) or a labelled part.
- `?place.role.attr=value` / `?!place.role.attr=value` — the part under
  `role` has `data[attr] == value` (`?machine_v1.part.state=semi`).  `attr`
  is any token attribute; state is just the first, most-used one.

Transition conditions may also reference *binding variables* — the tokens
a transition is about to consume.  `$` always means "the bound token":
`$var ID` matches the resource identity, and `$var.attr=value` requires
`data[attr] == value` on that exact token.  This is **per-token**, unlike
the `?place.role.attr=value` form which is existential over the whole
place.  It is what lets `place_done` (condition `$part.state=done`)
consume only a done part even when `holding` holds a semi alongside it.

## Tending choreography in `torquestation_goals`

V1 is the first-pass lane (raw→semi), V2 the second-pass lane (semi→done).
V1 has the priority: its machined semi is extracted before any V2 work.
Rule order encodes the rhythm: V1's semi is extracted, done parts leave,
the CNC cuts as soon as V1 holds fresh work, V2 is fed from holding, V1
is refilled, then either vise is loaded as needed.

| goal | when (abridged) | enables |
|---|---|---|
| `EXTRACT` | V1 has a semi (in CNC or at the station) | unload_V1, pick_part |
| `V2_OUT` | V2 has a done part (in CNC / at station / held) | unload_V2, pick_part, place_done |
| `MACHINE` | both spindles occupied, V1 carries no semi, some spindle has work | do_machine |
| `V2_IN` | a semi is held; V2 is empty at station or in CNC | unload_V2, place_held |
| `FEED_V1` | V1 is empty at the station, stock remains, a gripper is free | pick |
| `LOAD_V1` / `LOAD_V2` | that vise is at the station, its spindle free | load |
| `REFILL_V1` | an empty V1 sits in the CNC with stock left | unload_V1 |

`EXTRACT` outranks everything so a finished V1 part never waits behind
V2's done part — after a cut the robot pulls V1 first, then services V2.
`MACHINE` outranks `V2_IN` so a freshly loaded V1 part is cut before the
held semi is fed to V2.  `REFILL_V1` ranks last so bringing out an empty
V1 to reload can never starve done-part output or a V2 feed; the empty
reload only happens when both grippers are busy holding semis, where it
is unavoidable (the station must clear so V2 can be fed).

The `MACHINE` gate is essential: an ungated `do_machine` fires on empty
vises forever after the run completes.  Requiring "V1 carries no semi"
keeps lane discipline — V1's semi is extracted and fed to V2 rather than
cut to done in place — while the state transition table
(`{raw: semi, semi: done, done: done}`) advances whatever a spindle holds
and leaves an existing done part done.

## Validation

At engine construction the goal table is checked:

- every `@goal VALUE` in a condition must name a goal the table produces,
- every table value must be referenced by some transition (otherwise a
  latched goal would stall the pump),
- rule `when`s must be global predicates (no `?binding` variables, no
  `@goal`, no `$`), and may only reference real places.

## When does a resource need a goal?

A transition set needs a goal iff several transitions compete for one
exclusive resource, the winner is state-dependent, and the conflict isn't
already resolved by capacity or by a resource that already has a goal.

- **gripper ×2** — not exclusive; no forced ordering, no wrong pick.
- **station / machine_v1 / machine_v2** — exclusive but capacity-1; the
  overflow rule resolves conflicts, so the enabled set can't contain a
  wrong move.
- **do_machine** — the only transition that machines; no competing
  alternative.  But it *does* need the `MACHINE` gate to keep the machine
  from cutting empty vises after completion.
- **robot ×1** — the single shared exclusive resource behind every
  strategic move.  Which move is "right" depends on state, so the robot's
  moves carry the `@goal` gates.

## Alternatives considered

**HTN planning** would *generate* the choreography (decompose "process
part" into subtasks via state-dependent methods).  The decision table is a
hand-compiled HTN — its method-selection decisions compiled into the goal
rules.  Not the right fit now: the workflow is fixed and small, and a
planner would add generation machinery with no current consumer.  Revisit
if scenarios need dynamic task selection — rework, batching, choice among
equivalent resources, exception handling.  The CLIPS controller in
`world/` is already HTN-flavoured and is where that reasoning lives for
the world model; the petri engine stays a data-driven executor.
