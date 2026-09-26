# petri

A small **coloured Petri-net** runner with a live SVG front-end, designed for
exploring discrete-event manufacturing scenarios (machine tending, washing
lines, parts transfer) and reasoning about resource contention.

The core engine is hardware-agnostic — scenarios are described in **YAML**
and loaded at startup. There are no robots, CNCs or washers in the Python
code; just places, transitions, arcs, phases and tokens.

![Petri net web app](petri.png)

## Quick start

```bash
python -m venv .venv
.venv/bin/pip install -e .                  # -e '.[dev]' to also run the tests
.venv/bin/python -m petri                   # → http://127.0.0.1:8000
```

`python -m petri --scenario wash_heavy` switches the initial scene; the
dropdown in the top-bar lets you switch any time without restarting.

## Concepts

- **Place** — holds a multiset of tokens, optionally bounded by `capacity`.
  A place with `resource_pool: <type>` is the home of a fixed set of
  resource tokens (robots, CNCs, washers).
- **Token** — frozen, hashable. Carries a `kind`, a free-form `data` map,
  and may be **composite**: a token whose `parts` field maps roles to
  sub-tokens (e.g. `holding_in = {part, robot, cnc}`). Composites are the
  way the engine expresses "the robot is busy holding this part on its
  way to *that* CNC" — a single token, indivisible at the multiset level,
  that simultaneously occupies the robot, the part *and* the reserved
  CNC slot.
- **Transition** — declarative arcs only:
  - `consume` arcs bind input tokens to variables, with optional `unpack`
    that exposes the parts of a composite by role.
  - `produce` arcs reference variables (`ref:`) or repackage them into
    new composites (`pack:`). `is_return: true` marks arcs that just
    return resources to their pool — the UI can hide them.
  - `phases` are a sequence of `(name, duration)` steps. A phase with
    `manual: true` halts until an operator confirms it via the UI or
    `POST /api/complete-phase/{instance_id}`.
- **Manual resource gates** — at runtime, any resource (e.g. `CNC_A`) can
  be put into "manual" mode via the resource chip in the side panel; any
  phase whose binding includes that resource then waits for confirmation.

## Scenarios

YAML scenarios live in `petri/scenarios/`:

- `machine_tending.yaml` — 1 robot, 2 CNCs, 1 washer, 5 raw parts.
  Demonstrates composite tokens reserving the CNC slot at pick time so
  the robot is genuinely unavailable while it's holding a part.
- `wash_heavy.yaml` — 1 CNC, 3 washers; the wash phase is 3× the cut
  phase, so washers parallelise.

A scenario file is a 1:1 mapping to the dataclasses in `petri.net`:

```yaml
name: machine_tending
description: 1 robot, 2 CNCs, 1 washer
places:
  raw:        { label: Raw stock,  x: 80,  y: 100, tokens: [{label: P1}, ...] }
  robot_free: { label: Robot free, x: 80,  y: 220, resource_pool: robot,
                tokens: [{resource: { type: robot, id: R1 }}] }
  ...
transitions:
  pick:
    x: 280
    y: 160
    consume:
      - { place: raw,        bind: part }
      - { place: robot_free, bind: robot }
      - { place: cnc_free,   bind: cnc }
    produce:
      - { place: holding_in, pack: { roles: [part, robot, cnc], kind: holding_in } }
    phases:
      - { name: grasp, duration: 1 }
```

Four shorthands keep a scenario short:

```yaml
places:
  in_chuck:     {capacity: 1}            # no label: shown as "in chuck"
  gripper_free: {resource_pool: gripper}
transitions:
  pick:
    ticks: 4                             # one phase, named after the move
    occupies: [arm_out]                  # held while the move runs, then given back
    consume: [{place: source, bind: part}, {place: gripper_free, bind: gripper}]
    produce: [{place: in_gripper, pack: [gripper, part]}]
marking:
  gripper_free: [G1, G2]                 # bare ids in a pool: resources of its type
```

A **subnet template** (`petri/scenarios/subnets/*.yaml`) is a piece of
net used more than once. A scenario's `use:` expands it at load into
ordinary places and transitions, prefixed with the instance name, and
maps the template's `ports` onto its own places. The shipped `handover`
template is one pass of a part between a gripper and a workholding —
`insert`, `release`, `grip`, `withdraw`, with `both` for "gripped and
held". `flip_cell` uses it for the chuck:

```yaml
use:
  chuck:
    subnet: handover
    ports: {in_gripper: in_gripper, gripper_free: gripper_free, arm: arm_in,
            holder_open: chuck_open, in_holder: in_chuck}
```

Which handover style a cell uses is a rule, not a second template:
`never: "in_chuck, chuck_open"` leaves only both-closed (clamp before
release, grip before unclamp). A holder without a clamp is not a
handover: nothing can happen while the part is both in it and gripped.
The nest in `flip_cell` is a plain station — put a part down, pick it up
from the other side, which turns it over.

The UI draws an instance closed: one box with its name, the parts inside,
and what its moves are doing (running, next, or blocked). Click the box
to open it in place; click its label to close it again. Hand-drawn
`groups:` start open and close the same way.

## Architecture

```
petri/
  tokens.py          Token, ResourceToken, pack()
  net.py             InputArc / OutputArc / Ref / Pack / Place / Transition / PetriNet
  engine.py          PetriEngine — fire / step / complete_phase / fail
  events.py          append-only event log; powers the history scrubber
  scheduler.py       FirstAvailable, RandomChoice, RoundRobin
  builder.py         programmatic Flow() builder (used in tests)
  scenarios/         YAML loader + bundled .yaml files
  server.py          FastAPI + SSE pub/sub
  static/            single-page UI (vanilla JS, SVG)
```

### HTTP API

| Method · path                                | Purpose                                       |
| -------------------------------------------- | --------------------------------------------- |
| `GET  /api/state`                            | Full snapshot                                 |
| `GET  /api/scenarios`                        | List of loadable YAMLs                        |
| `GET  /api/events`                           | Event log                                     |
| `GET  /api/history/{seq}`                    | Marking + instances at event `seq`            |
| `GET  /api/stream`                           | **SSE** stream of snapshots (push)            |
| `GET  /api/layout?scenario=…`                | Saved layout for a scenario                   |
| `GET  /api/safety`                           | Workflow report, with example frames          |
| `GET  /api/workflows?scenario=…`             | Workflows written for a net                   |
| `POST /api/fire`                             | Fire a transition                             |
| `POST /api/tick`                             | Advance time by one tick (no firing)          |
| `POST /api/step`                             | Fire one scheduler choice **and** tick        |
| `POST /api/auto`                             | Configure server-side pump (Run/Auto/cadence) |
| `POST /api/scheduler`                        | Swap scheduler                                |
| `POST /api/reset`                            | Reset (optionally switching scenario)         |
| `POST /api/complete-phase/{instance_id}`     | Confirm a manual phase                        |
| `POST /api/return-tokens/{instance_id}`      | Resolve a failed instance: tokens go back     |
| `POST /api/manual-resource`                  | Toggle a per-resource manual gate             |
| `POST /api/layout`                           | Persist node positions to `.petri-layout/`    |

### Key design decisions

- **Composite tokens, not callbacks.** Output arcs are pure data
  (`Ref(name)` or `Pack(roles, kind)`); the engine materialises them by
  consulting the input binding. This is what lets scenarios live in
  YAML at all.
- **Robot is unavailable while holding a part.** Implemented by *reserving
  the destination at pick time* — the `pick` transition consumes the CNC
  slot and produces the composite `holding_in = {part, robot, cnc}`.
  The robot only re-enters `robot_free` after `load`. (See
  `tests/test_petri_core.py::test_robot_is_unavailable_while_holding_a_part`.)
- **SSE, not polling.** `Session._publish()` fans out the latest snapshot
  to every subscriber's queue with drop-oldest backpressure. A slow
  client never blocks the engine.
- **Step is unified with Auto.** `POST /api/step` runs exactly one
  iteration of the auto-loop body (fire scheduler choice + tick), so the
  Step button and the Auto loop produce identical traces.
- **Time and firing are orthogonal verbs.** `/api/tick` advances the
  clock only — useful when a dwell-time guard (e.g. wash min-age) is
  blocking and you want to age tokens without provoking the scheduler.
  `/api/step` is one full pump iteration (fire + tick). The pump itself
  has two modes via `/api/auto`: `with_scheduler=true` is **Auto** (full
  simulation); `with_scheduler=false` is **Run** (time advances, no
  firings — equivalent to repeated ticks). Run is a clock, not a job:
  it keeps ticking until explicitly stopped, even while no transition is
  currently running.
- **Pump is server-side and shared.** This is a multi-user system: every
  client subscribed to `/api/stream` sees the same pump. Toggling Run
  or Auto from one tab affects every viewer. There is no client-side
  auto-advance — that approach can't survive concurrent users.
- **History frames are states, not events.** `/api/history/-1` is the
  initial marking. `/api/history/N` is the state after event `N`.
  Scrubbing uses frame indices: frame 0 is initial, frame 1 is after
  event #0, etc. Historical frames include enabled transitions so
  active highlighting is based on that frame's marking.
- **Progress has two coordinates.** Running instances expose both
  current-phase progress and total transition progress. The graph uses
  total progress so multi-phase transitions do not appear to restart at
  phase boundaries; the sidebar spells this out as e.g.
  `total 4/6 · phase 2/2 rinse 1/3`.
- **Layout persistence.** Drag any node in edit mode; on toggle-off the
  positions are POSTed and saved under a hidden `.petri-layout/`
  directory. The next time that scenario loads, `PetriNet.with_layout`
  applies them.

## Tests

```bash
.venv/bin/pytest         # engine, scenarios, server
node --test 'tests/js/**/*.test.mjs'   # the static front-end's pure logic (net/activity indexes)
```

The SSE end-to-end test (`tests/test_server.py::test_sse_stream_yields_initial_snapshot`)
drives the ASGI protocol directly — no HTTP client, no sockets, no threads —
so it runs in <100 ms with no port races.

## Token aging & dwell-time guards

Each token tracks an `age` (in ticks) that the engine increments every
`tick()` while the token sits in a place. Output arcs reset the produced
token to age 0. Input arcs may declare `min_age: N` to refuse tokens
younger than `N` ticks — the dwell-time guard.

`wash_heavy.yaml` demonstrates this: a freshly-rinsed part must dwell 2
ticks in the `washed` place before the robot will pick it up. Tokens in
the UI render an outer arc that fills clockwise as their age approaches
the threshold, then closes into a green ring when eligible. Arcs with a
non-zero `min_age` are labelled `≥N` near the consuming end.

```yaml
consume:
  - { place: washed, bind: held, unpack: [part, washer], min_age: 2 }
```

Aging applies only to the outer token. Composite parts inside a
composite are not aged while travelling — they are not in any place
during transit. A failed instance keeps its consumed tokens until the
operator returns them; they then go back with their pre-fire ages
preserved (no rewinding).

## Deadlock avoidance (prototype)

`petri.safety.SafeSet` searches a scenario's whole state space once, with
part identity, supply, delivered parts and time forgotten, and marks each
state **safe** if the cell can still reach a cycle that delivers parts.
`SafeSet.filter(engine, enabled)` removes every binding that would lead
out of the safe set, counting what running instances will still deposit.

For `torquestation_goals` (goal table lifted, physics only) the search
finds 306 states, 9 of them doomed — all one circular wait: both grippers
hold semi parts while V2 holds a part. Nets with `min_age` guards are
refused.

A **workflow** (`petri/workflows/*.yaml`) trims a net's physics down to
what is wanted, without touching the net: it names the net and lists
rules in the goal-rule predicate grammar — `never:` for states the cell
must not enter, `never_fire:` for moves it must not make while a
condition holds — or `allow:`, the same the other way round, for a move
it may make only while one holds — and `impossible:` for states the net
itself must never reach:

```yaml
impossible:
  - "arm_in, door_closed"             # checked: the net's interlocks rule it out
never:
  - "in_chuck, chuck_open"            # never loose in the chuck: handovers both-closed
never_fire:
  clamp: "!in_chuck, !chuck.both"     # never clamp an empty chuck
# or, the same rule:  allow: {clamp: "in_chuck | chuck.both"}
```

Where a condition goes follows one test: **the net holds every move whose
outcome it describes truly; rules choose among those moves.** The CNC's
controller refuses to start a cycle with the door open, and an arm driven
into a shut door crashes rather than ending up inside — so both are the
net's, as `flip_cell` has them. Releasing a part into the open chuck
really happens, so forbidding it is a rule. An `impossible:` entry
removes nothing; the load fails, with an example, if the net can reach
it — so an edit that breaks an interlock is caught, not quietly covered
by a rule.

```bash
python -m petri.safety torquestation_routing   # what each rule removes, what is refused
python -m petri --scenario torquestation_goals --no-goals --workflow torquestation_routing
```

With `--workflow`, the side panel shows the workflow's report; **show**
draws an entry's example state on the canvas — a refused move's example
draws that move blocked — and **Live** returns. The pump and the operator's
Fire both go through the filter. A move it will not allow is shown **blocked** — dashed on the graph, its
reason in the sidebar — and firing a blocked move over HTTP is a 409 with the
reason. Without the flag nothing changes.

A workflow may also say what the pump should prefer among the moves it
allows, with the goal table lifted (`--no-goals`) — an active goal table
wins over either:

- `fewest_moves` — only moves on a shortest path to the next delivery.
  Keeps the cell producing, but serially.
- `throughput` — one plan from the workflow's `durations:`
  (`petri.rhythm`): the fastest finish of the parts left, and far from the
  end (over 50 parts) the steady rhythm it converges to. It picks one move
  per state, so what the Workflow panel shows is what Step and Auto do:
  **This run**, move by move, as lead-in, loop x k and lead-out, **show**
  drawing the cell at each tick. The steady rate is a reference number.
  Torquestation, shipped durations: 9 parts in 400 ticks, against 8 for
  the hand-written goal table and 6 for `fewest_moves`; the flip cell's 4
  parts in 144 ticks, the fastest finish there is (steady: 34 ticks a
  part).

## Multi-firing transitions

A transition with N enabled bindings can have N concurrent firings
alive at once. The Running side panel lists each instance separately
with its own progress bar and **Advance ▸** button (which short-circuits
the timer for timed phases, or confirms a manual one). Inside the
transition's rect, one tiny progress bar per concurrent instance stacks
along the bottom edge so multi-firing is visible at a glance.

## Auto-advance

The **auto-advance** toggle (default ON) and **Transition** delay
slider in the topbar control what happens after you click an enabled
transition: the client pumps `/api/step` at the chosen cadence until
the firing finishes, so playing with a model is one click per intent
rather than one click + N Step presses. Switch it off for fully
manual stepping.

## Open questions / next round

These are judgement calls made this round, recorded so they can be
revisited:

- **Aging granularity is coarse.** Age advances by exactly 1 per
  `step()`, regardless of any phase durations passing in the same tick.
  If a transition's phase has duration 5, tokens in adjacent places
  age by 5 over those 5 ticks (correctly), but there is no notion of
  sub-tick aging or wall-clock aging. May want a real-time rate later.
- **Composite parts don't age while in transit.** This was the simplest
  rule but may be wrong for some scenarios (e.g. a part being held by
  a robot that itself is contended for). If "in transit" needs to count
  as dwell, aging would need to walk into composites.
- **Auto-advance pump is client-side.** Closing the tab stops the
  ticking, even mid-firing. Acceptable for an interactive UI but worth
  remembering. The existing global Auto loop (`POST /api/auto`) is the
  server-side alternative.
- **`Advance ▸` short-circuits timed phases.** This is convenient for
  exploration but means the resulting trace is not a faithful
  simulation. May want a separate "skip" verb that records itself as
  an event rather than masquerading as a normal phase completion.
- **Min_age guard lives on the input arc, not the place.** A buffer
  with mixed downstream consumers (some patient, some impatient) gets
  per-arc semantics, which is more flexible but means the place itself
  is silent about the constraint. The arc label `≥N` makes this
  visible in the UI.
- **No persistence of run history across server restarts.** History is
  in-memory in the engine. The scenario YAMLs and `.petri-layout/`
  files survive, but events do not.

