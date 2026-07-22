# Concepts

This document explains the four core concepts that underpin the system: the **checker**, **oracle**, **journaling**, and **recovery**. Each section answers three questions: *what is it?*, *why do we need it?*, and *how does it work?*

---

## Journaling

**What it is.**  
Before the system does anything that changes the physical world, it writes "I'm about to do X" to a log. After X finishes, it writes "I finished X." This log is the *journal*. It's a list of entries, each with a kind (`INTENT` or `DONE`), the operation, and what it acts on.

**Why we need it.**  
Power can fail at any instant without warning. When the system boots back up, there's no way to ask the robot arm "were you in the middle of something?" The journal is the one reliable record of what was happening. Without it, you must assume the worst and re-check everything from scratch — or worse, guess.

**How it works.**  
Every operation that touches a part (move, machine, grasp) writes an `INTENT` entry before it starts and a `DONE` entry after it finishes.

```
Journal:
  1. INTENT   move raw_01 from tray_raw to arm_g1
  2. DONE     move raw_01 from tray_raw to arm_g1
  3. INTENT   cnc.run("OP1")
                ← power fails here
```

Entry 1–2: the move completed. Entry 3: the CNC was told to run, but no `DONE` followed. On reboot we see that `OP1` was started but never confirmed. That's the *only* ambiguity — everything else is known.

Between `INTENT` and `DONE` an operation is *in flight*. For fast operations (moving a token between software places) this window is near-zero. For physical operations (a robot moving for 2 seconds) it's real. The journal captures it cleanly.

---

## Recovery

**What it is.**  
Recovery is the procedure that runs on boot after a crash. It reads the journal, figures out what was in flight when power died, resolves each ambiguity, and returns the system to a known state so execution can resume.

**Why we need it.**  
Without recovery, a crash means either:
- Start the whole batch from scratch (waste)
- Guess at the state and hope nothing gets damaged (unsafe)
- Call a human to inspect every part and actuator (slow)

Recovery automates the third option — calling a human only where absolutely necessary, and with a precise question.

**How it works.**  
Recovery scans the journal for `INTENT` entries without a matching `DONE`. For each one:

| Operation | Resolution |
|---|---|
| **Prim** (arm.moveJ, cnc.run) | Primitives are *idempotent* — doing them twice is the same as doing them once. Just re-run it. The arm re-approaches; the CNC re-starts its program. No question needed. |
| **Move** (part from A to B) | If either place A or B has a sensor, read it and decide automatically. Otherwise, ask: "Part raw_01 was being moved from tray_raw to arm_g1. Where is it?" |
| **Rewrite** (machining) | Ask: "Was the rewrite applied? Is the part still raw, or now finished?" |

Once every in-flight operation has a `DONE` (either from the original run or from recovery), the journal is *complete*. Execution resumes by skipping everything that's marked `DONE` and re-attempting anything that isn't.

### Minimal example

```
Recovery on boot:
  Journal entries: [INTENT pick, DONE pick, INTENT load, DONE load, INTENT machine]
  In flight: machine (INTENT without DONE)
  Operation type: prim (cnc.run)
  → Re-run cnc.run("OP1")
  → Append synthetic DONE
  → Resume: skip pick, skip load, execute machine
```

### Sensed vs latent

A `sensed` place has a sensor (e.g., a part-present switch on the chuck). Recovery can read the sensor to resolve an in-flight move without asking a human. A `latent` place has no sensor — the only record of what's there is the journal. If the journal is ambiguous, you must ask.

---

## Checker

**What it is.**  
The checker is a program that reads your flow description (before you run it) and proves that certain bad things can never happen. It never executes anything — it walks through the steps symbolically, tracking what resources each flow holds and what it's waiting for.

**Why we need it.**  
Some bugs only appear under rare timing. Two flows might deadlock only if event A happens before event B, which happens only 0.1% of the time. The simulator might never hit that interleaving in a thousand runs. The checker finds it structurally — before any metal moves.

### What it checks

| Rule | What it prevents | Simple description |
|---|---|---|
| **Claim-before-leave** | A part leaving a safe place with nowhere to go | Don't pick up a part unless you've already reserved where it's going next. |
| **Wait-only-while-parked** | Blocking with a part in a non-parkable place | Don't wait for a machine while holding a part in your gripper. Put it down first. |
| **No cross-flow cycles** | Two flows blocking each other forever | If flow A holds X and wants Y, flow B must not hold Y and want X. |

### Minimal example — a bug the checker catches

```
Flow A:  reserve { lock arm_motion; lock cnc_use } → machine → ...
Flow B:  reserve { lock cnc_use; lock arm_motion } → machine → ...
```

The checker sees:
- A holds `arm_motion`, wants `cnc_use`
- B holds `cnc_use`, wants `arm_motion`
- This is a cycle → **VIOLATION**

Without the checker, this might work fine in testing (A wins the race, completes, releases both locks; B proceeds). But in production, when timing goes the other way, both flows hold one lock and wait for the other — forever.

### How it works internally

The checker walks each flow step by step. At each `reserve`, it records what the flow already holds and what it's asking for. Between reserves, it tracks where each part is and what claims cover its next moves. At the end, it:
- Reports any rule violations with a human-readable reason
- Classifies each place as *pipeline* (safe backpressure) or *shared* (must watch for deadlock)
- Produces a *derivation report* showing its reasoning

---

## Oracle

**What it is.**  
The oracle is an independent, exhaustive explorer. It takes the same cell and flow description as the checker, but instead of analyzing symbolically, it *tries every possible schedule* — every ordering of events that physics allows. It's separate from the runtime so it can catch bugs in the runtime itself.

**Why we need it.**  
The checker can have bugs. The runtime can have bugs. The oracle is the referee. If the checker says "this is safe" but the oracle finds a reachable deadlock, the checker is wrong. If the runtime always completes but the oracle finds a schedule that wedges, the runtime has a blind spot.

**How it works.**  
The oracle compiles the flows into their underlying Petri net transitions (atoms), then does a graph search over all reachable states. It doesn't care about time — only ordering. Every state is a snapshot of where every token is. From each state, every enabled transition can fire next, producing a new state. The search is memoized — the oracle never visits the same state twice.

### Terminal state classification

| Label | What it means | Is this bad? |
|---|---|---|
| `completed` | All flows finished; every part in a sink place | ✅ Good |
| `stalled` | No flow can advance, but all parts are in safe places (parked) | ⚠️ Safe starvation — annoying but physically harmless |
| `wedged` | No flow can advance, and some part is in a non-parkable place (e.g., mid-air in a gripper) | 🚫 Physical jam — the rules must prevent this |
| `violation` | A claim or lock error happened during execution | 💥 Program bug |

### Minimal example

```
oracle(one_cycle, [two_clones])
→ states: 212
→ completed: 1 schedule
→ stalled: 0
→ wedged: 0
→ violation: 0
→ CONFLUENT: yes
```

"Confluent" means every schedule reaches the same final marking. It's a strong guarantee: the program's outcome doesn't depend on luck.

### Why it's independent

The oracle re-implements the token semantics from scratch. It doesn't call the runtime's `step()` method. This is deliberate — if the runtime has a bug (say, it forgets to consume a token), the oracle will find a state the runtime would never produce, and we'll see the mismatch.

---

## How they fit together

```
        You write: flow definitions + cell description
                         │
                    ┌────▼────┐
                    │ Checker │  Static: catches bugs before runtime
                    └────┬────┘
                         │ passes?
                    ┌────▼────┐
                    │ Runtime │  Executes the flow, logs to journal
                    └────┬────┘
                         │ crash?
                    ┌────▼────┐
                    │Recovery │  Reads journal, resolves ambiguities
                    └────┬────┘
                         │ resume
                    ┌────▼────┐
                    │ Runtime │  Continues from where it left off
                    └────┬────┘
                         │
               ┌─────────▼─────────┐
               │ Oracle            │  Exhaustively checks everything
               │ (run offline,     │  the checker and runtime do
               │  on the corpus)   │
               └───────────────────┘
```

The checker proves safety. The runtime executes safely. Recovery ensures crashes don't lose state. The oracle proves the whole stack is correct.

Each layer catches what the layer below structurally cannot see:
- The checker can't see runtime timing (the oracle does)
- The runtime can't see crashed state (recovery does)
- Recovery can't detect design flaws (the checker does)
- The checker can't verify its own reasoning (the oracle does)
