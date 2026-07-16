# Validation plan

Goal: build confidence in the DESIGN.md semantics before any parser or UI.
Strategy: implement the kernel as an **embedded DSL in Python** — flows are
plain data structures interpreted by a discrete-event simulator. Every
milestone's programs become the golden regression corpus the eventual
surface syntax must reproduce.

Cross-cutting from day one: deterministic simulated time (seeded randomness
when it arrives), and fault injection at the mock-device layer.

## M1 — Kernel + simulated execution  [done]

Types: Place, Part, Lock, claims (token/slot/lock), steps (Prim, Move,
Rewrite, Seq, Par, Task, Reserve, Release, events). Discrete-event executor
on simulated time with mock devices (configurable durations).

Runtime already enforces the semantics cheaply:
- Prims assert their `needs` locks are held.
- A part may not move without an unconsumed slot claim at the destination
  (runtime claim-before-leave; the static version is M2).
- Reserve is atomic; the sim detects and reports wedged states.

Pass criteria (tests):
- The full `one_cycle` flow (pick → load → op1 rewrite → unload → put ×2)
  runs to completion with correct final marking.
- Door-close overlaps retraction but never starts before `!clear_of_door`.
- `arm.motion` is free for the whole `cnc.run` window.
- A flow missing the chuck claim fails with a pointable ClaimError; a prim
  without its lock fails with LockError; an un-emitted await → Wedged.

## M2 — Static claim checker + consequences report  [done]

Rule 2 (claim-before-leave, per segment) as static analysis over a flow,
plus a human-readable derivation report: segments, claim coverage, pipeline
vs shared places, legal wait points. Seeded-bug corpus: pick without chuck
claim, flip with released claim, rewrite without output capacity — each
rejected with a reason; good flows pass.

Findings:
- Slot claims had to become **leases** (held across a part's departure
  until explicit Release or flow end) — one-shot consumed claims cannot
  express "claim held throughout the flip". This is now the kernel/sim
  semantics too, and it immediately caught a real bug in one_cycle: the
  gripper lease from segment 1 was never released, so segment 2's reserve
  of two grippers wedged. The fix is the design doc's own line: release
  the gripper with the arm before machining.
- Classification by claim scopes works as designed: two_ops visits the
  chuck 3 times under one lease -> single scope -> pipeline; grippers are
  claimed in 2 scopes of one_cycle -> SHARED.
- Static checks catch hazards runtime luck hides: pick_then_reserve runs
  fine uncontended but is flagged (reserve while part mid-air in gripper).

Checker limitations to revisit in M5: Par branches are walked sequentially
(no cross-branch interleaving analysis); event ordering within a branch is
runtime-checked only; rule 3's cross-flow cycle analysis (siphons) is not
yet implemented — M5's oracle will measure what that misses.

## M3 — Contention + backpressure  [done]

Two concurrent `one_cycle` flows sharing arm + CNC. Fill tray_out and
assert the finished part waits in the chuck (backpressure) with no wedge.

Early finding (M1 smoke test): two flows serialize completely — correctly.
B may not pick while A machines, because claim-before-leave requires B to
hold a chuck-slot claim first and A's part occupies the chuck. With no
parkable buffer place, cycles serialize on the chuck.

Findings:
- Backpressure works as designed: with tray_out cap 2 and a slow operator
  drain, B's finished part waits ~23s parked in the chuck and the run
  completes when the drain frees slots; with a fast drain the stall is
  zero. No wedge in either case.
- A parkable staging buffer does produce pipelining (B picks during A's
  machining), but it only pays when the machining window is long enough
  to hide the pick+stage inside it: sweep showed plain wins by 1.2s at
  8s machining, staged wins by a flat 3.1s from 15s machining up
  (approach=8s tray). General principle the sim surfaced: staging adds
  handling work to the arm — the bottleneck — so it must be fully hidden
  inside machine time to be worth it.
- Follow-up idea: one_cycle holds the arm through its whole tray-sorting
  tail. Splitting that tail with finer-grained release/reserve (legal —
  all parts parked) would let the next flow's load slip in earlier.

## M4 — Journal + systematic crash recovery  [done]

Write-ahead journal (intent/done per prim). Harness kills execution at
every journal boundary, reboots, reconstructs the marking from journal +
sensed state, asserts it is unambiguous or yields the right minimal
question (answered from a script), resumes, and completes correctly.

Findings:
- 630 crash scenarios green across the corpus (192 one_cycle pair, 100
  two_ops flip, 242 staged pair, 96 with a chuck sensor), each resuming
  to a final marking identical to the golden run.
- The clean decomposition: recovery = *completing the journal*. Steps get
  structural ids (index path in the step tree), so "resume" is just the
  ordinary interpreter skipping (flow, sid) pairs the journal records as
  done. In-flight prims are idempotent -> re-run, no question. The only
  genuine ambiguity is an in-flight part transfer (move/rewrite), and
  those are journal-atomic, so at most ONE can be unresolved per crash —
  the question set is minimal by construction.
- Sensed vs latent works end-to-end: giving the chuck a part-present
  sensor cut human questions from 14 to 10 for one flow (the two
  chuck-adjacent transfers resolve silently); the machining rewrite
  still asks "unprocessed or finished?" — the design doc's scenario.
- Not yet modeled (future): non-idempotent prims needing `recover`
  clauses; device state vars with latent posts (gripper width); crash
  DURING a question dialog; salvage of parts found in non-parkable
  places when the journal is lost entirely (cold-start recovery).

## Expressiveness check — dual-vice CNC tending  [done]

Scenario: two vices shuttled by a fork between a two-berth CNC and a
torque station; parts pass through both vices (raw -> int in A,
int -> fin in B); an intermediary part rides a gripper across both vice
swaps; start/end-of-batch cycles differ.

Two kernel extensions were needed, both general:
- **Carrier parts** (Part.cap > 0): mobile places. Contents ride along
  for free (their location is the carrier's id, which doesn't change when
  the carrier moves); slots inside carriers are claimable; checker
  parkability is transitive through the carrier's current location.
- **Berth claims** (TokenClaim with_berth): claiming a token also leases
  the spot it stands in, bound as `{bind}.berth` — the standing-start
  analog of holding a lease across a flip. Without it a vice taken to the
  torque station has no claimed way back (seeded bug, caught statically
  and at runtime).

Everything else was already expressible; the batch is a Python builder
whose conditionals produce the start/end special cases. Whole-batch
leases on grippers/fork/torque/vice-jaws make each machine cycle a single
claim scope. Validation: checker OK (and its report reads as a per-cycle
transcript of the scenario), runtime completes with the right marking,
312 crash scenarios recover (80 needed a question — e.g. an in-flight
vice transfer asks "where is vice_A?").

Not modeled yet: clamped/unclamped as state gating parkability (a vice at
the torque station unclamped with a part is arguably not parked), and
running the machine with the door coordination omitted here.

## M5 — Soundness oracle for the deadlock rules  [done]

Exhaustive interleaving explorer over all reachable markings of small
configurations. Property: every program the M2/M5 checker accepts has zero
reachable wedged states. Also measure conservatism (rejected programs with
no reachable wedge). Run over the corpus + randomly generated small flows.

Implementation: workcell/explore.py — an untimed small-step semantics,
independent of sim.py (an oracle sharing the implementation under test
can't catch its bugs). Untimed interleavings are a superset of all timed
schedules. Terminals: completed / stalled (deadlock, all parts parked) /
wedged (deadlock, part somewhere non-parkable) / violation (claim or lock
error en route).

Findings:
- Oracle property holds on the corpus: one_cycle pair, two_ops flip,
  staged pair, vice batch — zero wedged, zero violation, zero stalled,
  and CONFLUENT (every interleaving reaches the same final marking).
- Rule-3 violations produce real, reachable wedges: pick_then_reserve
  contending with a cnc-then-arm flow has both a completing schedule and
  a physically-jammed one (witness trace: rival takes cnc, culprit picks
  a part mid-air, both block). The timed sim only ever sees one schedule
  — exactly why the oracle exists. The checker rejects the culprit.
- The documented gap is confirmed and MEASURED: two checker-accepted
  flows taking locks in opposite orders (arm->cnc vs cnc->arm) reach a
  `stalled` terminal — safe starvation, all parts parked, physically
  harmless but a liveness bug. (Closed by rule 4, next section.)
- Backpressure without a drain: every interleaving stalls parked, none
  wedges — the safe-stall/wedge distinction is real and observable.
- Unexpected but coherent finding: corpus state spaces are TINY (212
  states for the one_cycle pair) because broad claims serialize the cell
  hard. The explorer verifiably explores (disjoint-resource flows produce
  the full product space); the corridor shape is the claims at work. A
  future claim-narrowing pass that unlocks concurrency will show up as a
  state-count jump (regression-tested).

Future: random small-flow generation for fuzzing the checker/oracle pair;
partial-order reduction if state spaces ever grow.

Future exploration — structural guarantees over runtime discipline:
- Typed slots (`accepts=` on places/carriers) to make wrong-state
  insertion structurally impossible, recovering the one virtue of
  place-per-state encodings.
- Compile flows + cell to an explicit P/T net (explore.py is 80% there);
  pin down our net class (carriers push past S3PR toward mobile-resource
  RAS).
- Siphon extraction/emptiability as a principled backend for rule 4:
  accepts more than lock-ordering, still structural. Validate against
  the oracle; measure recovered conservatism.
- Monitor-place synthesis: a drainable siphon yields an auto-proposed
  claim ("add this to both reserves") — fix-suggesting, not rejecting.
  Note: monitor places ARE claims; the hand-written rules were manual
  supervisory control all along.
- Caveat that keeps rules attractive: deadlock-freedom is
  marking-dependent (2 vs 3 grippers), rules survive cell
  reconfiguration; and runtime checks stay as cheap tripwires either way.

## Gap closure — rule 4: cross-flow wait cycles  [done]

check_program(cell, flows) in check.py: per-flow checks plus a
whole-program pass. Each reserve after a flow's first contributes
held->wanted edges (locks, slot groups, token types, carrier slots still
held -> resources requested). Tarjan SCCs over the union graph; a
nontrivial SCC whose internal edges span >= 2 flow instances is a
violation. Callers pass the flow multiset that may run concurrently
(duplicates = clones).

Findings:
- Certified by the oracle in BOTH directions: rejected programs (opposite
  lock orders; incremental gripper grabs by two clones) have reachable
  `stalled` terminals; the repaired versions (consistent order; single
  instance) are accepted and explore stall-free.
- Self-loops on multi-unit groups matter: two clones each holding one
  gripper of two while wanting a second starve each other — caught by
  counting a self-edge SCC with >= 2 instance tags. The same flow alone
  is sequential with itself and correctly accepted.
- The whole corpus (pairs, mixed combos, drain, vice batch) passes — the
  broad-claims style writes naturally cycle-free programs.
- Out of scope, documented in DESIGN.md §5: capacity starvation by parts
  no drain removes (backpressure needs an environment actor, not a claim
  ordering).
