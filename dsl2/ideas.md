# Ideas to explore

## Quick reference

| Concept | What it is | Status |
|---|---|---|
| **Typed place** | A single place node whose arcs connect to named sockets; compiles to multiple P/T places with a mutex invariant | Concept agreed |
| **Socket** | A named connection point on a place (e.g. `gripper[empty]`, `cnc[free]`) | Naming TBD, concept agreed |
| **Lock arc** | An arc that claims a socket on the destination; the token stays on the destination, not on the gripper | Unclear if just sugar or new primitive |
| **Unlock / swap arcs** | Explicit arcs that convert a lock to a token or free it | Exploratory — needs examples |
| **Equipment as domain contract** | Each equipment type declares its own state enum; sockets derive from that | Needs design |

## Typed places

A place that carries a typed domain determines which **sockets** its arcs connect to.
The compiler generates one P/T place per domain value plus a mutex invariant
(at most one token across the set). The user never juggles inverse places
manually.

```
gripper = net.state_place("gripper", domain=["empty", "holding_raw", "holding_finished"])
```

Arc syntax draws from a specific socket of the place:

```
gripper[empty] + infeed.parts → gripper[holding_raw]      # pick
gripper[holding_raw] + cnc[free] → gripper[empty] + cnc[occupied]  # place
```

The mutex guarantees `gripper[empty]`, `gripper[holding_raw]`,
`gripper[holding_finished]` can never hold tokens simultaneously.
A transition that reads from two sockets of the same mutex place is a
compile error.

### Open questions

- Should the domain declaration live on the equipment type (CNC declares
  `states=["free", "pending", "occupied"]`) or as a standalone place
  declaration?  Equipment-as-domain-contract seems more self-documenting.
- Domain values: enum strings, or something richer (payload, type params)?

### What this buys

| Concern | Before | After |
|---|---|---|
| Places to draw per gripper | 3 (empty, holding_raw, holding_finished) | 1 with 3 sockets |
| Intermediate grip state | Separate place per gripper | Socket on the destination |
| Lock conceptualization | "moved the cnc.idle token" | "cnc is pending" |
| Mutex | Manual invariant | Compiler-enforced domain constraint |

---

## Lock arc / unlock arc / swap arc

A **lock arc** claims a socket on the *destination* resource at pick-up time,
rather than moving the destination's free-token to the gripper.  The token
stays on the destination in a reserved state.  This removes the intermediate
gripper place from the visual graph.

```
pick:   gripper[empty] + infeed.parts  →  gripper[holding_raw]  (lock cnc[free])
place:  gripper[holding_raw]  →  gripper[empty]  (swap cnc[pending] → cnc[occupied])
```

Semantically the lock behaves like a token from the destination's domain
(`cnc[pending]`).  The mutex on `cnc`'s domain prevents anyone else from
claiming it.

### Why it might be more expressive

A lock arc *could* be syntactic sugar for `cnc[free] → cnc[pending]`
(pick) and `cnc[pending] → cnc[occupied]` (place).  In that case it
adds no new P/T capability — just a nicer notation.

Explicit **unlock** and **swap** arcs *might* go beyond what pure P/T
nets express naturally.  For example, a swap arc that atomically
replaces a lock token with a part token might create a simpler graph
for the dual-gripper swap scenario.  This needs worked examples to
decide.

### Open questions

- Is a lock arc just desugar (linear chain), or does it need new arc
  semantics?
- If new semantics, what's the firing rule?  (Must match an existing
  lock?  Consumes and produces in one step?)
- Unlock: does it just free the lock (return to `cnc[free]`)?  Or
  discard the part?
- Can a lock survive across net boundaries (e.g. a conveyor that
  reservations a CNC slot for an approaching part)?

---

## Equipment as domain contract

Each equipment type exposes its state domain as part of its interface.

```python
class CNC(Equipment):
    states = ["free", "pending", "occupied"]

    def __init__(self, name):
        self.chamber = StatePlace(f"{name}.chamber", domain=CNC.states,
                                  initial="free")
```

The methods `provide()` and `accept()` return socket references instead
of assembling raw P/T arcs.  This is mostly a refactoring of the
current protocol.

---

## To decide with worked examples

1. Does the typed-place model eliminate the need for explicit
   unlock/swap arcs, or do the arc types earn their keep?
2. Should lock arcs be a first-class concept or just sugar over
   linear chains on the destination's domain?
3. Where does the "somewhere between pickup and placement" part
   token live while only a lock is on the destination?
   (Current answer: it lives on the gripper socket.)
