# Workcell DSL — design sketch

A concise DSL for coordinating manufacturing workcells (robot arms, CNCs,
vises, AMRs). Petri-net semantics underneath; reserve/release syntax on top.

## 1. Core model

Everything reduces to a **colored Petri net with place capacities**, but the
surface syntax never talks about tokens appearing from thin air:

| Surface concept | Net concept | Examples |
|---|---|---|
| `place` — a physical location that can hold parts | place with capacity | tray slot, gripper, chuck, AMR deck |
| part instance | colored token (type + identity) | `p: raw`, `a: refA` |
| `lock` — an actuator/mutex | place holding 1 (or N) anonymous tokens | `arm.motion`, `cnc.use` |
| `move p: A -> B` | transition consuming token in A, producing in B | pick, load |
| `rewrite p -> a + b` | transition with different in/out colors | machining op |
| `reserve` | atomic acquisition of lock tokens + capacity claims | block header |

Two kinds of resources fall out naturally:

- **Identity resources** (the common case): a specific gripper, a specific
  chuck. They are places of capacity 1, or locks.
- **Fungible resources** (occasionally): "any raw part in the tray", "any
  free output slot". Selection binds an identity at reserve time (`p: raw
  from tray_raw` picks *some* token and thereafter `p` is that part).

A part may itself be a **carrier** (capacity > 0): a mobile place — vice,
pallet, AMR deck. Other parts sit *inside* it (their location is the
carrier's id) and ride along implicitly when the carrier moves; slots
inside a carrier are claimable like any place. A token claimed
`with_berth` also leases the spot it currently stands in, so
take-out-and-put-back cycles (vice to torque station and back) keep the
return berth reserved. Parkability is transitive: a part in a vice at the
torque station is parked; the same part while the vice rides the fork is
not.

Safety rests on two distinct properties — one declared, one derived:

- **Parkable** (declared, physical): a part can sit here passively and
  indefinitely — no actuator working, safe across a power cut, obstructing
  nothing. Trays and a closed chuck are parkable; so, physically, is a
  self-locking gripper — but usually only in certain poses.
- **Safe wait point** (derived, systemic): a parkable place where waiting
  cannot participate in a circular wait. This is *not* a local property of
  the place — it depends on the place's role in the flow graph and on what
  claims are held. The compiler computes it; the author never declares it.

The core safety rule:

> A part may only leave a parkable place if the claims already held cover
> every move and rewrite up to its next parkable place.

## 2. Declarations

```
# part types (token colors)
part raw
part refA
part refB

place tray_raw  cap 12  init raw*12   parkable
place tray_out  cap 24                parkable
place catcher   cap 4                 parkable      # cnc parts catcher

machine arm
  lock  motion                        # exclusive right to move the arm
  state zone : freespace|in_cnc|over_tray  ~ latent
  place g1 cap 1  parkable when zone = freespace    # self-locking gripper:
  place g2 cap 1  parkable when zone = freespace    # physically fine to hold
  state g1.holds  ~ latent                          # a part parked in space
  state g2.holds  ~ latent
  state g1.width : real ~ latent

machine cnc
  lock  use
  place chuck cap 1  parkable when chuck_closed
  state door        : open|closed  ~ sensed
  state chuck_closed: bool         ~ sensed

# obstruction: a state predicate that implicitly locks other resources.
# The analysis treats "arm parked inside the machine" as holding these locks,
# so it is never a safe wait point even though the gripper is parkable.
obstructs arm.zone = in_cnc : cnc.door, cnc.run
```

`~ sensed` vs `~ latent` drives recovery (§6): sensed state is re-read at
boot; latent state comes from the journal, and if the journal is ambiguous,
from asking the user.

Primitives are leaf actions that map directly to device commands. They
declare what they need and what they change:

```
prim arm.moveJ(traj)          needs arm.motion     post arm.zone = _
prim arm.moveL(pose)          needs arm.motion
prim arm.set_width(g, w)      needs -              post g.width = w
prim arm.grasp(g)             needs arm.motion
prim cnc.door(open|closed)    needs cnc.use        post cnc.door = _
prim cnc.chuck(open|closed)   needs cnc.use        post cnc.chuck_closed = _
prim cnc.run(program)         needs cnc.use
```

Trajectory arguments can be predetermined or deferred to a policy:

```
arm.moveJ(traj.above_tray)            # named, taught offline
arm.moveJ(policy("approach_tray"))    # resolved at runtime from environment
```

## 3. Tasks — composition with full detail

Tasks are reusable blocks. They look atomic at call sites but expand to
arbitrary seq/par structure inside. `seq` is the default; steps on one line
joined by `;` are sequential; `par` introduces parallel branches.

```
task pick(p: raw @ tray_raw -> g: arm.gripper)
  needs arm.motion
  par                                   # width prep overlaps the approach
    arm.set_width(g, grasp_width(p))
    arm.moveJ(traj.above_tray)
  arm.moveL(hover(p))
  arm.moveL(pose(p))
  arm.grasp(g)
  move p: tray_raw -> g                 # the net transition
  arm.moveL(clear_neighbors(p))         # straight up until base clears tray
  arm.moveJ(traj.freespace)
```

### Events: parallelism gated on progress *within* a step

A step can emit a named event with `!name`; a sibling branch waits with
`await name`. This expresses "close the door in parallel, but only once the
robot is clear of it":

```
task unload(c: cnc.chuck -> g: arm.gripper)
  needs arm.motion, cnc.use
  cnc.door(open)
  arm.moveJ(traj.into_cnc)
  arm.grasp(g); cnc.chuck(open)
  move p: c -> g
  par
    seq
      arm.moveL(retract_from_chuck)  !clear_of_door
      arm.moveJ(traj.freespace)
    seq
      await clear_of_door
      cnc.door(closed)
```

Events are scoped to the enclosing task; a task that wants to expose one
declares it in its signature (`task unload(...) emits clear_of_door`) so a
caller's parallel branch can synchronize on it.

### Rewrites: non-fungible token transformation

Machining consumes one part and produces others — not from thin air, but as
an explicit rewrite bound to places:

```
task op1(c: cnc.chuck)
  needs cnc.use
  pre   c holds p: raw
  cnc.door(closed)
  cnc.run("OP1")
  rewrite p -> a: refA @ c, b: refB @ catcher
```

Rewrite outputs are treated like move destinations: capacity for `a` and
`b` must be claimed before the rewrite is reachable from the last parked
state (here: a slot in `catcher`; `a` reuses `p`'s own claim on the chuck).

## 4. Flows — reserve / release

A `flow` is a schedulable workflow instance. `reserve` acquires locks,
part claims, and capacity claims **atomically** (all-or-nothing — no
hold-and-wait). A capacity claim is a **lease**: a part moving out of the
leased slot empties it but the lease stays held, which is what keeps a
claim scope open across re-visits (the flip in §5). `release` frees locks
and leases early; everything auto-releases at flow end.

Claims are **lazy**: each `reserve` needs to cover only the segments up to
the next parked state, not the whole flow. Downstream congestion is then
absorbed as backpressure at parkable places instead of being locked out
up front.

```
flow one_cycle
  reserve
    p : raw from tray_raw           # claim a specific (chosen) token
    g : free in arm.gripper*        # any empty gripper — binds g1 or g2
    c : slot in cnc.chuck           # destination claimed BEFORE pick
    cb: slot in catcher             # op1's second output needs a home
    arm.motion, cnc.use

  pick(p -> g)
  load(g -> c)                      # doors/chuck detail inside the task
  release arm.motion, g             # arm free for other flows while machining

  op1(c)                            # p becomes a @ chuck, b @ catcher

  reserve                           # legal: a and b are both parked
    g : free in arm.gripper*
    oa: slot in tray_out            # claimed only now — if tray_out is full,
    ob: slot in tray_out            # the part waits in the chuck (backpressure)
    arm.motion

  unload(c -> g);  put(g -> oa)
  pick_catcher(b -> g); put(g -> ob)
```

Multiple flows run concurrently and compete for reservations; the runtime is
the scheduler. Independent flows need no coordination syntax at all — the
claims *are* the coordination.

## 5. Deadlock freedom

### Pipeline places vs shared resources

Why is waiting in the chuck harmless while waiting in the gripper can wedge
the cell? Not because the chuck holds parts better — because of their roles
in the flow graph:

- The chuck (in the one-op flow) serves **exactly one stage**: raw parts in
  via `load`, machined parts out via `unload`, one direction. A part waiting
  there because tray_out is full blocks only *upstream* work; everything
  downstream keeps draining, so the wait always resolves. That is pipeline
  **backpressure** — a throughput cost, never a liveness one. In net terms
  these are marked-graph places (single producer / single consumer).
- The gripper serves **several stages** (tray→chuck, chuck→tray, catcher→
  tray). Parking a part in it blocks multiple stages at once — possibly the
  very stage that would free the destination the parked part is waiting for
  (part in gripper waits for chuck; chuck's occupant waits for gripper).
  Shared places like this are where circular wait lives, and they are
  exactly what siphon-based deadlock analysis (the S³PR literature on
  resource-allocation nets) is built to find.

Both properties are computed from the net + declared flows, never declared.

### Claim scope, not visit count

"Serves one stage" is measured in **claim scopes**, not syntactic visits.
A place used several times under one continuously-held claim collapses,
from every other flow's perspective, into a single stage with one entry and
one exit:

```
flow two_ops
  reserve p: raw from tray_raw, g: free in arm.gripper*,
          c: slot in cnc.chuck, arm.motion, cnc.use
  pick(p -> g); load(g -> c)
  op1(c)                       # p  -> p1 @ c
  flip(c, g)                   # p1: c -> g, reorient, g -> c
  op2(c)                       # p1 -> p2 @ c
  ...
```

The chuck is visited three times, but the claim `c` is held throughout, so
no other flow can interleave: the block is one stage. During the flip the
part's move `c -> g -> c` is fully covered by held claims — legal.

Release `c` (or fail to hold it) across the flip, and the flipped part in
the gripper has no claimed destination: a compile-time violation of the
claim-before-leave rule, which is exactly the run that could wedge — another
flow takes the chuck while our part hangs mid-air. The dangerous variant is
not merely riskier; it is statically rejected.

### The rules

1. **Atomic acquisition.** Each `reserve` clause is all-or-nothing, so a
   flow never holds part of a claim set while waiting for the rest.
2. **Claim-before-leave, per segment.** Between one parked state and the
   next, every move and rewrite must be covered by already-held claims and
   locks. Checked per segment — this is what makes lazy claiming (§4) sound.
3. **Wait only while parked.** A flow may block on a `reserve` only where
   all its parts are in parkable places (waiting is then physically safe —
   proven from declared effects and `obstructs` clauses).

4. **No cross-flow wait cycles.** Over the declared concurrent flow set,
   every reserve after a flow's first contributes held->wanted edges
   (resources still held at that point -> resources the reserve requests:
   locks, slot groups, token types, carrier slots). A cycle in the union
   graph spanning >= 2 flow instances is rejected: it is a reachable
   schedule in which each flow blocks forever — parked and physically
   safe by rule 3, but starving. Atomic acquisition (rule 1) cannot
   prevent this *between* reserves; a consistent global acquisition order
   or merged reserves breaks the cycle. (Capacity starvation by parts a
   drain never removes is out of scope — that is backpressure, resolved
   by the environment, not a claim cycle.)

Rule 3 is why the mid-flow `release arm.motion` in §4 is safe: the part is
in a closed chuck, `obstructs` says nothing is blocked, and the second
`reserve` cannot cycle — any flow holding a gripper has, by rule 2, already
claimed a destination that cannot be our chuck slot, so it can always drain.

## 6. Recovery

Every primitive is journaled write-ahead: `intent(step)` before issuing the
device command, `done(step, post-state)` after confirmation. On boot:

1. Re-read all `~ sensed` state from devices.
2. Reconstruct `~ latent` state from the journal.
3. If the crash landed between `intent` and `done`, the affected
   post-conditions are unknown. If they're sensed — resolved automatically.
   If latent — the runtime generates a **minimal question set** from the
   declared state model, e.g.:

   > Gripper g1: journal says `grasp` was issued but not confirmed.
   > What is in g1?  (a) nothing  (b) raw part  (c) refA part

4. With the marking pinned down, resume: completed steps are skipped,
   the interrupted step re-runs from its `recover` clause if it has one,
   else from its start if idempotent, else escalates to the user.

Parts found in **non-parkable** places at boot (part in a gripper inside
the machine, mid-air over the tray) trigger a salvage dialog constrained by
the same claim rules: the runtime lists destinations with free capacity and
asks where to put it — so "is it safe to open the gripper?" is never
guessed.

```
task pick(...)
  recover
    if p in g:        resume at arm.moveL(clear_neighbors(p))
    if p in tray_raw: restart
```

## 7. Why this is still a Petri net

Locks are places with one token; `reserve` is a transition consuming them;
capacity claims are tokens in complement places; moves and rewrites are
ordinary transitions; a claim scope is a transition-refinement boundary
(the reserved block abstracts to a single transition for other flows).
Pipeline places are marked-graph places; shared places make the net an
S³PR-style resource-allocation net, so siphon analysis backs rule 3,
reachability backs rule 2, boundedness backs capacity checks — and the
marking *is* the recovery state in §6. The DSL is a syntax for writing
well-formed nets, not a new formalism.

## 8. Open questions

- **Pose-conditional parkability.** `parkable when zone = freespace` needs
  the zone state to be reliable; zones are latent and journal-derived.
  How coarse can zones be before the analysis gets too conservative?
- **Timeouts / faults during execution** (not just at boot): a `fault`
  handler per task, reusing the salvage machinery.
- **Starvation and fairness.** The rules prevent wedging, not unfairness:
  a flow could wait at a reserve indefinitely while others cycle. Scheduling
  policy (FIFO vs earliest-deadline) is a runtime concern, but may want
  DSL hints (priorities, aging).
- **Policy-driven trajectories** need a contract: what does the policy
  guarantee about end state, so post-conditions still hold?
- **Algorithm choice for rule 3.** Full siphon enumeration is exponential;
  S³PR-restricted nets have polynomial special cases. Decide how much net
  generality the DSL admits vs how strong a static guarantee it promises.
- **AMRs**: model the deck as a mobile `place`; docking as a lock on the
  station. Fits the model, needs a worked example.
