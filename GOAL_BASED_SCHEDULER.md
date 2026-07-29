# Goal-based scheduler

Conditions keep drifting into "must be true at any time" global predicates
(holding, gripper_free, !source, ?!machine_v1.*) because the current
scheduler (FirstAvailable) is stateless.  Every transition has to encode
"is this the right moment for me to fire?" — which bleeds into every other
transition's domain.

## Core idea

**Conditions** answer *can I?* (local, resource-focused).  
**Goal table** answers *should I?* (strategic priority, explicit sequence).

A goal is an ordered sequence of steps for one process thread.  The
scheduler commits to a goal until it's done, only re-evaluating when a
new opportunity arises (a transition outside the current goal's plan
becomes enabled).

## Model

```
GOAL_TABLE:
  ┌──────────────────────────────────────────────────────────┐
  │ priority 90: process_V1                                  │
  │   when: $vise V1, ?part                                  │
  │   steps: [load_V1, do_machine, unload_V1, pick_part]     │
  │   done: ?!machine_v1.semipart, ?!station.semipart        │
  ├──────────────────────────────────────────────────────────┤
  │ priority 80: process_V2                                  │
  │   when: ?semipart2 | ?donepart2                          │
  │   steps: [unload_V2, pick_part, place_done]              │
  │   done: ?!machine_v2.donepart, ?!holding.donepart        │
  └──────────────────────────────────────────────────────────┘
```

- **when** — condition to activate the goal (a transition becomes enabled)
- **steps** — transition IDs to fire in order
- **done** — condition to deactivate (goal satisfied)

## Scheduler loop

1.  If a goal is **active**, try its current step.  If enabled, fire it.
2.  If the current step is blocked (not enough resources), don't stall
    the pump — check other goals' enabled steps and fire those
    concurrently.  Parallelism is implicit via resource tokens
    (e.g. robot_free serialises; non-conflicting steps proceed in any
    order).
3.  When `done` is met, deactivate the goal and pick the next
    highest-priority goal whose `when` is true.
4.  **Re-consult:** if a transition NOT in the current goal's steps
    becomes enabled, the scheduler *may* preempt to a higher-priority
    goal.  Re-consultation is optional — leaving it out gives strict
    goal commitment; adding it allows responsiveness.

## Consequences

Conditions become purely local:
- `pick`: `$vise V1` — V1 at station, ready for a part
- `load_V1`: `$vise V1, ?part` — V1 has raw (never need to load empty;
  the goal system wouldn't pick it)
- `do_machine`: `?part1 | ?semipart2` — any vise has work
- `unload_V1`: `?semipart` — V1 has processed content
- `unload_V2`: `?donepart` — V2 has processed content (no V1 guard
  needed — goal priority ensures V1 runs first)

No more `holding, !gripper_free`, `?!machine_v1.semipart`, `!source` in
conditions.  Those were scheduling decisions dressed up as resource
checks.

## Open questions

1.  **Re-consultation:** should re-consultation pause the active goal
    (temporary preemption) or only fire step from other goals when the
    active goal's step is blocked?

2.  **Preconditions vs readiness:** steps already check the transition
    condition (resource availability).  Do goals need extra
    preconditions beyond the `when` trigger?

3.  **Parallel goals:** the model allows one active goal, with other
    goals' enabled steps firing opportunistically.  An alternative: let
    multiple goals be active simultaneously, each tracking its own
    step index.  The scheduler fires the highest-priority step across
    all active goals.

4.  **Startup state:** the initial marking may already satisfy a goal's
    `when` (e.g. V2 is in the machine from the start).  Should goals
    be evaluated immediately, or only after a manual fire?

5.  **Steps vs phases:** executor transitions already decompose into
    primitive phases (MoveTo, PickPart, …).  Should a goal step fire
    the whole transition (all phases), or could a goal schedule
    individual phases for finer-grained concurrency?
