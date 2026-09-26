# Cell setup — design notes

The decisions behind the cell-setup work on branch `dsl`, and why. The
code says *what*; this says *why*, so a review can challenge the reasons
rather than rediscover them. Device-side principles are in
`PRINCIPLES.md`; change discipline in `AGENTS.md`.

## The goal

A way to set up a cell and configure its workflows easily: describe the
equipment, say what must never happen and what is best, and let the
system work out how to run it — safely, and as fast as the equipment
allows.

## Three layers

| Layer | File | Says |
|---|---|---|
| **Net** — physics | `petri/scenarios/<cell>.yaml` | what exists, every move the equipment can make, how long it takes, the interlocks it really has |
| **Workflow** — rules | `petri/workflows/<name>.yaml` | states that must be impossible, states and moves we choose to forbid, what counts as a delivery, what is best |
| **Plan** — computed | `petri/safety.py`, `petri/rhythm.py` | the safe states, the blocked moves with reasons, the schedule the pump follows |

A workflow names its net; a net never names a workflow. Running a net
without a workflow changes nothing that existed before.

## Decisions

**Net or rule: one test.** The net holds every move whose outcome it
describes truly; rules choose among those moves. The CNC's controller
refuses to start a cycle with the door open, and an arm driven into a
shut door crashes rather than ending up inside — both are the net's.
Releasing a part into the open chuck really happens, so forbidding it is
a rule. *History:* all interlocks were once rules (a demo that the rule
layer works); that left the door "floating" in the graph and made the
net claim outcomes that cannot happen, so they moved back.

**Safety invariants are checked, not enforced.** `impossible:` lists
states the net must never reach; it removes nothing, and the load fails
with an example if the net can reach one. A `never:` rule would quietly
take over if an edit broke an interlock — the cell stays safe, but the
claim "the equipment prevents this" becomes false unnoticed.

**Safe states instead of planning to the end.** The state space is finite
once part identity, supply, delivered parts and time are forgotten. A
state is safe if it can reach a cycle that delivers; the filter refuses
exactly the moves out of the safe set — the most permissive rule that
cannot deadlock. Judged on the marking after running instances land.

**One plan, one move per state.** Near the end of a batch (≤ 50 parts
left) the fastest finish; far from it, the steady rhythm (Howard's policy
iteration, maximum mean cycle over the timed state space). Ties: wait if
as good, else the steady move, else the first. So the schedule on screen
and what Step/Auto fire are the same — an earlier version showed one and
did another.

**Move rules are few, and read either way.** `never_fire: {t: P}` and
`allow: {t: P}` (the same rule, negated) — one per move. Deny-by-default
was proposed and not built: it turns the plan back into a hand-written
program (the torquestation goal table made 8 parts where the plan made 9),
and the plan never wanders into odd states on its own; faults and manual
moves do, and the safe set covers those.

**Templates hold one mechanism's physics; the parent keeps the rest.**
`handover` is a part passing between a gripper and a holder — insert,
release, grip, withdraw, with `both` for "gripped and held". Who drives
the clamp stays in the parent, so a power chuck and a robot-clamped vise
are the same template. The handover *style* is a rule, not a second
template: `never: in_holder, holder_open` leaves only both-closed. A
template may name only its ports and its own places.

**A clampless holder is not a handover.** Nothing can happen while a part
is both in a nest and gripped, so the four moves were two with nothing
between. The regrasp nest is a plain station: put, and pick from the
other side (`face: {A: B, B: A}`).

**Process state and orientation are separate attributes.** `state`
(raw → op1 → done) and `face` (A/B); a machine op names the face it
needs. A station's intake condition (`put_nest` takes `op1` parts, the
tray takes `done` ones) is the station's, not the plan's — without it the
flip cell's state space grows from 3,352 to 16,712 states for nothing.

**Reads are conditions.** A condition tests a place without taking its
token, drawn as a dotted read arc (`!place`: an inhibitor, circle end).
The flip cell reads the door and the chuck rather than holding them.

## Assumptions the model leans on

- **One move per step, then a tick.** A one-tick move lands before the
  next starts, so the arm is never "between places" in any timed state.
  The flip cell's door is only *read* by `enter` and not touched by
  `leave`; that is safe only because both take one tick (a test fails if
  either is made slower). With real devices, where a move takes
  wall-clock time, `enter`/`leave` should hold the door again.
- **The atomic analysis cannot see timing.** `SafeSet` treats every firing
  as instant; overlap is only in `Rhythm`'s timed space.
- **Size.** Exhaustive search: the flip cell is 2,514 physics states and
  about 6 s for analysis plus plan. Unguarded attributes multiply states
  quickly (the nest example above); the limit is 50,000 states.

## Proposed, not built

- **`routine:`** — sub-goals as a cycle of target states in the workflow;
  the planner reaches each by the fastest safe path, filling in handovers
  and interlocks. Checks each target is reachable at load, and reports
  the routine's rate against the best. Would replace the `@goal` gates
  that `torquestation_goals` wires into its net.
- **Smaller scenario files** — layout in its own file; `count:` for parts;
  an `actuator` template for door and chuck, which needs per-instance
  `conditions:` (a form of template parameters).

## Deferred by choice

Template parameters and `for_each`; WIP-limit rules; folding repeated
moves in the schedule (to come from the net's structure, not from parsing
schedules); renaming nest/station to one plant word.

## Open questions for a review

- Is the net/rule test right, and is it easy to apply for someone who is
  not a Petri-net person?
- Does the design hold on a second cell — two CNCs sharing an arm, or a
  robot-clamped vise?
- Exhaustive search: where does it stop scaling, and what replaces it?
- Is the one-tick assumption hiding a real gap between the model and a
  cell with real device timing?
- What here does not earn its keep?
