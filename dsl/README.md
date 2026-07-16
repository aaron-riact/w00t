# workcell — a coordination language for manufacturing cells

## Running it

Plain Python (3.10+), no dependencies beyond `pytest` for the test suite.
There is no CLI and no hardware layer yet — you run it by executing flows
against a simulated cell, from Python or the tests:

```bash
cd dsl
python3 -m pytest tests/          # the whole validation suite (50 tests)
python3 -m pytest tests/test_vices.py -q    # just one scenario

# run a flow and watch the schedule it produces:
python3 -c "
from workcell.cells import demo
from workcell.sim import Sim
sim = Sim(demo.build_cell())
sim.run([demo.one_cycle()])
for r in sim.timeline: print(f'{r.start:6.1f} -> {r.end:6.1f}  {r.path}')
"

# ask the checker what a flow means before running it:
python3 -c "
from workcell.cells import demo
from workcell.check import check, render
cell = demo.build_cell()
print(render(cell, [check(cell, demo.two_ops())]))
"
```

Everything below explains what you just ran.

---

A small language for coordinating the machines in a workshop — robot arms,
CNC machines, vices, torque stations, AMRs — with three promises that are
*checked*, not hoped for:

1. **A part never leaves a safe resting place unless its whole journey to
   the next one is already reserved.** No part ever hangs mid-air waiting
   for a spot that might not come free.
2. **The cell can lose power at any instant and know, on reboot, where
   everything is** — or ask you the one question it genuinely can't answer.
3. **What the checker accepts cannot physically jam**, and that claim is
   itself verified by exhaustively executing every possible schedule of
   the corpus.

There is deliberately no parser yet. Programs are plain Python data
structures (an *embedded* DSL) so the semantics could be validated before
any syntax was frozen. Every program written so far doubles as the golden
test corpus the eventual surface syntax must reproduce. `DESIGN.md` holds
the language design; `PLAN.md` is the validation log.

---

## Quick start (the deep end)

```bash
python3 -m pytest tests/   # 50 tests: corpus, crash matrices, oracle property
```

A complete program — claim everything the journey needs, then move:

```python
from workcell.kernel import (Flow, Task, Reserve, TokenClaim, SlotClaim,
                             LockClaim, Move, Prim)
from workcell.cells import demo
from workcell.check import check, render
from workcell.sim import Sim

cell = demo.build_cell()

move_one = Flow("move_one", [
    Reserve([                                  # atomic: all or nothing
        TokenClaim("p", "raw", "tray_raw"),    # some raw part in the tray
        SlotClaim("g", ("arm.g1", "arm.g2")),  # any free gripper
        SlotClaim("o", ("tray_out",)),         # destination BEFORE we pick
        LockClaim("arm.motion"),
    ]),
    Task("transfer", [
        Prim("arm.moveJ", 1.5, "above_tray", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Move("p", src="tray_raw", dst="g"),    # the token transition
        Prim("arm.moveJ", 1.2, "above_out", needs=("arm.motion",)),
        Prim("arm.open_gripper", 0.2, needs=("arm.motion",)),
        Move("p", src="g", dst="o"),
    ]),
])

print(render(cell, [check(cell, move_one)]))   # static verdict + derivation
Sim(cell).run([move_one])                      # timed execution
```

Five instruments, one program:

```python
from workcell.check import check, check_program, render
from workcell.sim import Sim
from workcell.recovery import recover
from workcell.explore import explore

check(cell, flow)            # per-flow rules 1-3 + consequences report
check_program(cell, flows)   # + rule 4: cross-flow wait cycles
Sim(cell).run(flows)         # timed run -> timeline, lock log, journal
recover(journal, cell, ask, sense)   # complete a crashed journal, then
Sim(cell).run(flows, journal=...)    #   resume: skip what's done
explore(cell, flows)         # EVERY schedule -> completed/stalled/wedged
```

The corpus to crib from lives in `workcell/cells/`:

- `demo.py` — one arm + one CNC: `one_cycle` (pick/load/machine/unload,
  door coordinated by events), `two_ops` (flip a part in the chuck under
  one held lease), `one_cycle_staged` (buffer place buys pipelining),
  `drain` (an operator emptying the tray), plus seeded-bug variants that
  the checker must reject.
- `vices.py` — the dual-vice cell: vices are *carrier* parts shuttled by a
  fork between a two-berth CNC and a torque station; `vice_batch(n)` is a
  Python builder whose conditionals produce the start/end-of-batch special
  cases.

The crash harness (`tests/test_recovery.py::crash_everywhere`) kills a run
at every journal boundary, reboots, answers the recovery questions from
ground truth, resumes, and requires the exact golden final marking —
hundreds of scenarios per flow.

---

## The long way in

### The shape of the problem

A workshop cell is a small distributed system with gravity. A robot must
not pick a part it has nowhere to put. A door must not close on a robot's
wrist. Two flows sharing one arm must not deadlock each other. When power
fails mid-grasp, the system must come back knowing whether the part is in
the gripper or still on the tray — and if it can't know (no sensor), it
must ask, not guess. And workflows need full motion detail: approach
trajectories, grasp widths, chuck and door sequencing — with parallelism
where physics allows it ("close the door while retracting, but only once
the arm is clear").

### One model underneath: places, tokens, locks

Everything reduces to a colored Petri net, but the surface never talks
about tokens appearing from thin air:

- Physical **locations** — tray slots, grippers, chucks, a vice's jaws —
  are *places with capacity*.
- **Parts** are *tokens with identity* that occupy places. Machining is a
  `Rewrite`: one token consumed, others produced — not from nowhere, but
  at declared destinations.
- **Actuators** — the right to move the arm, to command the CNC — are
  *locks*.
- A **carrier** is a part that is also a place (a vice, a pallet, an AMR
  deck): parts sit inside it and ride along when it moves.

Movable resources with identity, fungible stock ("any raw part"), and
token transformation all live in one vocabulary, so a whole workflow is
just claims plus moves plus device commands.

### Claims are the coordination

A `Reserve` atomically acquires everything a stretch of work needs: locks,
specific-or-any tokens, and capacity *leases* on destination slots. Two
rules make this safe rather than polite:

- **Claim-before-leave.** A part may only leave a *parkable* place if the
  claims already held cover every move up to its next parkable place. The
  checker proves this per program point. It is why "pick up a part, then
  discover the machine is full" is a compile error here, not a 2 a.m.
  phone call.
- **Wait only while parked.** A flow may block on a reserve only when all
  its parts are somewhere they can rest indefinitely. Waiting in a closed
  chuck is backpressure; waiting mid-air is forbidden.

Claims are **leases**, not one-shot tickets: moving a part out of a leased
slot empties the lease but keeps it held. That single decision is what
makes real workflows expressible — flipping a part in the chuck (out,
reorient, back in, all under one lease), or lifting a vice to the torque
station while its machine berth stays reserved for the return trip
(`with_berth`). A place visited many times under one continuously-held
lease is, to everyone else, a single stage: this is measured in **claim
scopes**, not visit counts.

### Why deadlock-freedom is layered, not monolithic

Four rules, each closing a different door:

1. **Atomic acquisition** — a reserve is all-or-nothing, so a flow never
   holds half a claim set while waiting for the rest.
2. **Claim-before-leave** — parts can't strand in mid-air.
3. **Wait only while parked** — blocking is always physically safe.
4. **No cross-flow wait cycles** — across the declared set of concurrent
   flows, "what I hold while blocking" must never form a cycle with "what
   you hold while blocking". Caught statically from the held→wanted graph.

Rules 1–3 make every reachable deadlock at worst a *stall* (everything
parked, nothing broken); rule 4 eliminates the stalls a claim cycle can
cause. What remains is honest backpressure — a full output tray waits for
an operator, which no static analysis can conjure away.

### The instruments, and what each one has actually caught

**The checker** (`check.py`) proves the rules and prints a *derivation
report*: segments between reserves, which claim covers each move, which
places are pipeline stages vs shared resources. Reading it against your
intuition is how you debug the rules, not just the program. It statically
rejected: picking with no chuck claim, flipping after releasing the chuck
lease, reserving while a part hangs in a gripper, an `await` no one emits,
returning a vice with no berth.

**The simulator** (`sim.py`) runs flows on simulated time with mock
devices and enforces the same rules dynamically. It answers *quantitative*
questions the checker can't: it showed that a staging buffer only pays for
itself when the machining window is long enough to hide the pick inside it
(1.2 s **loss** at 8 s machining, flat 3.1 s **win** from 15 s up), and it
demonstrates backpressure resolving through a slow operator, part parked
in the chuck for 23 s, no wedge.

**The journal + recovery** (`recovery.py`). Every primitive is journaled
write-ahead; every step has a structural id stable across runs. Recovery
is just *completing the journal*: idempotent device commands re-run; the
only genuine ambiguity is an in-flight part transfer, and those are
journal-atomic, so at most one per crash — the minimal-question property
falls out by construction. "Power was lost while raw_00 was being
transferred tray_raw → arm.g1. Where is it now?" is a generated question,
answered once, and the run resumes. 900+ systematic crash points across
the corpus all recover to the exact golden marking.

**The oracle** (`explore.py`) is the reason to trust any of the above: an
independent, untimed re-implementation of the semantics that executes
*every* schedule, not the one the simulator's clock happens to pick.
It proved the corpus wedge-free and *confluent* (every interleaving ends
in the same marking), confirmed that a rule-3 violation has a real
reachable jam — including schedules where the same program completes
fine, which is exactly the "it worked in testing" trap — and certified
rule 4 in both directions: rejected programs demonstrably stall, repaired
ones demonstrably don't.

The stack is the point. Each layer catches what the previous one
structurally cannot, and the corpus threads through all of them: a new
scenario (the dual-vice cell arrived exactly this way) gets expressed
once, then inherits checking, simulation, crash-recovery testing, and
schedule exhaustion for free.

---

## Glossary

**Atom** — the explorer's unit of execution: one step of one flow, fired
atomically between interleaving points.

**Backpressure** — a part waiting in a parkable place because downstream
capacity is full. Blocks only upstream work and resolves when the sink
drains; a throughput cost, never a safety one. Contrast *wedge*.

**Berth (claim)** — `TokenClaim(..., with_berth=True)`: claiming a token
also leases the spot it currently stands in (bound as `<bind>.berth`), so
take-out-and-put-back keeps the return slot reserved.

**Carrier** — a part with capacity (`Part.cap > 0`): a mobile place, e.g.
a vice or pallet. Parts inside it ride along when it moves; its slots are
claimable; parkability of its contents is inherited from wherever the
carrier currently is.

**Cell** — the static world: places, locks, and the initial parts.

**Claim** — what a `Reserve` acquires: a `LockClaim` (an actuator), a
`TokenClaim` (a part, by type and place, bound to a name), or a
`SlotClaim` (one unit of capacity, becoming a *lease*).

**Claim scope** — the stretch of a flow over which a lease is held
continuously. A place revisited many times inside one scope is a single
stage to every other flow; scopes, not visit counts, drive the
pipeline/shared classification and rule 4.

**Claim-before-leave** — rule 2: a part may leave a parkable place only if
held claims cover every move and rewrite up to its next parkable place.

**Confluence** — the oracle-verified property that every legal
interleaving of a program ends in the same final marking.

**Emit / await** — intra-task events: a `Prim` can emit a named event on
completion (`emits="clear_of_door"`), and a parallel branch can
`AwaitEvent` it. Scoped to the enclosing `Task`, so two uses of the same
task never cross-talk.

**Flow** — one schedulable workflow instance: a tree of reserves,
releases, tasks, and steps. Flows compete for claims; the claims *are*
the coordination.

**Held→wanted graph** — rule 4's structure: for each reserve after a
flow's first, edges from every resource still held to every resource
requested. A cycle spanning ≥ 2 flow instances is a reachable mutual
stall.

**Journal** — the write-ahead log: `intent` before each primitive or
transfer, `done` after confirmation; atomic entries for reserve, release,
and flow end. Replaying it reconstructs both the marking and the control
state (locks, leases, bindings).

**Latent / sensed** — whether a fact is re-readable at boot. A sensed
place (chuck with a part-present switch) resolves crash ambiguity
silently; a latent one (gripper, tray) may require asking the user.

**Lease** — an acquired `SlotClaim`: one reserved unit of capacity in a
place. A part moving in fills it; moving out empties it *but the lease
stays held* until released explicitly or at flow end.

**Lock** — exclusive right to an actuator (`arm.motion`, `cnc.use`).
Not a place: holds no parts, just serializes command authority.

**Marking** — Petri-net word for "where every token is right now": the
complete part-location state. The journal's replay target and recovery's
ground truth.

**Move** — the primitive marking transition: relocate one part. Its
destination must name a held, *empty* lease — this is where
claim-before-leave is enforced.

**Oracle** (the explorer) — an independent, untimed implementation of the
semantics that runs every interleaving of a program and classifies every
terminal state. Exists so claims about the checker and simulator are
verified, not asserted.

**Parkable** — declared, physical property of a place: a part can sit
here indefinitely with no actuator working and no harm done (tray, closed
chuck — yes; gripper, fork — no). Transitive through carriers.

**Part** (token) — a physical item with identity and a current place.
Created at cell definition or by rewrites; consumed by rewrites.

**Pipeline place / shared place** — derived classification. A place
serving one claim scope per flow is a pipeline stage: waiting there is
backpressure. A place claimed in several scopes (the gripper) is a shared
resource: where deadlock analysis must look.

**Prim** — a leaf device command with a duration and lock requirements
(`arm.moveL`, `cnc.door_close`, `torque.clamp`). Idempotent by
convention, which is what lets recovery re-run interrupted ones freely.

**Release** — free locks and/or leases early, before flow end. Everything
un-released frees automatically when the flow completes.

**Reserve** — the atomic acquisition step: all listed claims are granted
together or the flow blocks (legally only while parked — rule 3).

**Rewrite** — token transformation at a machine: consume one part,
produce others at declared destinations (`raw → intermediary` in place,
offcut into the catcher). Outputs need capacity like any move.

**Sid** (structural id) — a step's index path in its flow's step tree.
Stable across runs regardless of timing, which is what lets a resumed run
match journal entries to steps.

**Stalled / wedged** — the two flavors of deadlock the oracle
distinguishes. *Stalled*: everything parked; physically safe starvation
(rule 4's territory). *Wedged*: some part is somewhere non-parkable; the
physical jam rules 1–3 make unreachable.

**Task** — a named, reusable block of steps. Atomic at its call site,
arbitrary seq/par detail inside, and the scope boundary for events.

**Wedge** — see stalled/wedged. The failure mode this whole design
exists to prevent: a deadlock with a part (or robot) stuck somewhere it
cannot safely stay.

---

## Repository map

```
workcell/kernel.py     the types — this IS the language, for now
workcell/sim.py        timed discrete-event executor, journal, replay
workcell/check.py      rules 1-3 per flow + consequences report; rule 4 program-wide
workcell/recovery.py   boot-time journal completion + generated questions
workcell/explore.py    the oracle: exhaustive interleaving explorer
workcell/cells/        example cells and flows — the golden corpus
tests/                 50 tests: corpus, seeded bugs, crash matrices, oracle property
DESIGN.md              language design (model, rules, future surface syntax)
PLAN.md                validation log: milestones, findings, open items
```
