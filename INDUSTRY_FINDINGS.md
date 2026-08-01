# Industry findings — devices, ownership, provenance, connectivity

Research notes gathered while designing the workcell control layer. Each
section: what the industry does, then what it implies for this codebase — with
the reasoning chain from the design conversations, so the *why* survives along
with the *what*. This is a living reference, not a spec — extend it as new
questions come up.

## 1. The world is a federation of devices, and each device owns its state

The mental model "devices ARE the world, each writing only its own state" is
how the industry actually models distributed control:

- **W3C Web of Things (WoT)** — a device is a *Thing* that owns its
  Interaction Affordances: `Property` (state it exposes, readable/observable),
  `Action` (a capability it can invoke), `Event` (async notifications). There is
  **no central world ledger**; the "world" is the set of Things. A Thing Model
  (TM) is the reusable, device-agnostic description of a Thing's state +
  capabilities; a Thing Description (TD) is a TM bound to concrete protocol
  `forms` (HTTP/MQTT/CoAP/Modbus/OPC UA).
- **OPC UA** — each device is a *server* owning its own AddressSpace nodes
  (objects, variables, methods). The world is a **federation of servers**, each
  the sole writer of its nodes. Every value carries a `SourceTimestamp` and a
  quality status (Good / Uncertain / Bad). The OPC Foundation explicitly maps
  WoT Thing Descriptions onto the OPC UA address space — the two models are
  recognized as the same idea.
- **Digital twins** — the cloud twin is a *Thing mirror* of a physical device.
  Its canonical behaviour on reconnect is **state reconciliation**: buffer
  commands while offline, then reconcile the twin's state with the device's on
  reconnect (the "connecting" semantics we discussed).

**Implication for us:** the world model is the *aggregate view* of per-device
state, not a separate ledger. Each device should be the sole writer of its own
state (`Device.describe_state()`), and the world is the composition. A
coherence concern (a part's location, which spans arm/gripper/machine) is where
two devices' streams must stay consistent — the AGENTS.md rule that *a token is
"evidence of presence in a place"; it cannot be in two places at once*,
enforced at the point a part's custody changes. The shared objects (parts)
evolve through device operations: the *part's* stream is written by whichever
device acted on it, so its provenance is "the last device that wrote it," not a
single owner.

## 2. Connectivity: an open per-device statement, not a bit

"Some devices don't really have a connected state, e.g. IO devices." The
industry agrees — and the honest answer is to report the truth:

- **WoT** — a Thing has **no "connected" bit**. Connectivity lives in the
  `forms` / protocol bindings, and a Thing may be reachable over several
  protocols at once. Connection state belongs to the *binding*, not the Thing.
- **OPC UA** — a device is a server; contact is a client session. Critically,
  **lost contact is surfaced as quality on the value** (`Bad_NoCommunication`):
  the data goes stale, the device does not get a "disconnected" flag.
- **OPC UA FX — Connecting Devices (Part 81)** — connections are modeled as
  **first-class objects between devices**, each with its own state machine. The
  *connection* is the stateful entity, not the device.
- **Zigbee2MQTT availability** (commercial precedent) — `online`/`offline` is
  the **radio link** health, not a device property. It is **opt-in per device**
  because for many devices it is meaningless or unmeasurable: passive battery
  devices cannot be pinged, so availability is *inferred from check-ins*, and a
  device with no persistent link semantics gets no availability state at all.
- **IO devices** — an IO module's "connection" is its **fieldbus segment to the
  master** (Profinet/EtherCAT/IO-Link at Purdue Level 0-1); the module's state
  is its I/O values. When the segment dies, the values go stale (quality), not
  the module "disconnecting."

But "no bit" was too coarse. There are times you know for certain that
something is not connected, and that should be surfaced; other things are less
clear. The design question is what a per-device statement should look like,
since the truth varies along a spectrum:

> **The connectedness spectrum.** *Wired IO:* the concept doesn't exist —
> you report exactly that; the best you can later do is a timeout error when
> "IO did not go high within expected time." *Field bus:* transport may be
> connected without your interesting values being reported correctly. *Active
> device:* round trips working, field data validated, all systems expected to
> respond to active commands. So we want a per-device open statement about its
> connectedness, ranging from "impossible to tell, communication is not
> connection oriented" to "round trips actively working, field data validated,
> all systems expected to respond to active commands."

**Implication for us:** connectivity is not a boolean badge; it is an *open,
per-device statement* produced by the transport/binding layer, with an honest
"concept doesn't exist" terminal. A wired IO device reports that it has no
connection state; a field bus reports transport-up-but-values-unverified; an
active peer reports round-trips-validated. Separately from that statement we
keep the two axes that are actually about the *runtime*:

- **declared ↔ provisioned** (`is_bound`) — a net requirement matched to a
  device whose capabilities satisfy it. This is our existing `provision()`,
  kept **fail-fast** (a declared-but-unsatisfied requirement raises at startup;
  the panel just reflects it).
- **reachability** — the connectedness statement above, surfaced only where a
  real transport exists, manifesting later as *stale values* (quality), not as
  a badge with one meaning. Simulated devices report nothing (there is no
  transport); wired IO reports "not connection oriented."

## 3. Provenance: real vs simulated, and state as a fold over events

Two questions tangled here: *what is the state,* and *can it be trusted.*

**The failed idea — a declaration of lying.** The first cut had simulated
adapters call `mark_derived` on paths, so the trust barrier could distinguish
"derived" state from "observed" state. It died on its own logic:

- *Naming:* derived from what? The word describes an operation, not a source.
- *Clunk:* everyone who lies has to declare they are lying. The simulator has to
  know its own untrustworthiness and say so, at every write site.
- *The killer:* **a simulated device's paths are only untrustworthy if the
  simulated capability was actually exercised.** Declarations don't matter;
  actual writes do. Setup/declared state stays trusted regardless of who wrote
  it — the fact that a path is on a simulated device's list is irrelevant until
  that device actually wrote the value.

**The working model — mark at write time, by the entity that knows.** The
creating entity knows whether it is simulated; so the *writer* stamps its own
state, once, as part of writing it. A real adapter stamps `real`; a simulated
adapter stamps `simulated` (the legacy drivers that write world state through
`step(w, prim)` are the current writers and stamp accordingly). No separate
lie-declaration step, no parallel map to maintain. Naming: **real** and
**simulated** for now.

**Where it's heading — event sourcing.** Industry's answer to "what did a real
device actually do, and when" is a log of immutable facts:

- State is a **projection over an append-only, immutable event log** — facts
  that happened cannot be altered, only followed by more facts. Each event
  carries a timestamp and an **issuer** (who produced it).
- Per-entity streams: each device/part has its own stream; replay reconstructs
  the state at any time T; **playback** is replaying the log — "a record of what
  real devices did at what times."
- The "self-observation" question dissolves: you don't diff state to infer what
  happened — the events *are* the record. You diff only to verify a device's
  account against the log (a reconciliation, not a source of facts).
- Existing provenance vocabularies agree: PROV-O (`wasDerivedFrom` /
  `wasAttributedTo`), data-lineage tooling (OpenLineage, Marquez), and signed
  supply chains (SLSA/in-toto) all tag a fact with its producer and only trust
  facts whose chain is trusted.

**Implication for us:** we already have the seed — the engine event log and the
device command handles (`CommandHandle` streams). A future reframe makes the
world a projection of device event streams; trust falls out of the producing
device's nature (**real** vs **simulated**), and "what happened when" is
answerable by replay. This is the target, not this increment; the immediate
change is only the stamp-at-write reframing of the existing `mark_derived` /
`mark_observed` machinery.

## 4. Capabilities vs skills vs services (the AAS Capability-Skill-Service model)

How Industry 4.0 decomposes "a device can do X" (the IDTA submodels, DFKI/KIT;
the formal CSS/CaSkMan ontology):

- **Capability** — *what* a resource can do: declarative, reusable, with typed
  inputs/outputs and preconditions/effects (VDI 3682 process flows). This is the
  WoT `Action` and ros_control's **command interface**.
- **Skill** — the *executable realization* of a capability: exposes a state
  machine and parameters, possibly data-driven (a MoveIt motion plan, a PLCopen
  motion command, a recipe).
- **Service** — the *concrete endpoint/operation* where a skill runs on a
  specific asset (a running command, with progress and result).

This is the C/S/S work from Köcher, Hildebrandt & Ruskowski (IEEE ETFA 2024,
"Mapping of OPC UA FX to AAS and the Capability/Skill/Service Model"), the W3C
WoT Action Affordance (input/output data schemas, time-consuming invocation),
and the newer "Toward a Mapping of Capability and Skill Models using AAS"
(arxiv) bridging OPC UA skills, AAS submodels, and the ontology.

## 5. Effects are world primitives, not scenario predicates

The trap: a capability is a *device* concept, but a plan reasoner reasons about
*situations*. The bridge is that a capability's **effect** is stated in world
primitives, never in scenario vocabulary:

- `arm.at_station` is a scenario predicate — it names a situation. The
  capability that produces it doesn't know what a "station" is; it knows
  `("arm", "position") = station`. Effects compile down to world primitives
  like position.
- **Dependencies name results, never verbs.** A requirement to "move to CNC"
  is satisfied by any capability whose *effect* is `arm position = cnc` — not
  by a command named `moveJ`. moveJ and moveL produce the *same effect*
  (robot at pose) and differ only by **constraint kind** (straight-line path) —
  the PLCopen `MC_MoveDirect` vs `MC_MoveLinear` precedent.
- Because capabilities know nothing about scenarios, the *precondition* tables
  and the *effect* tables are both expressed over world primitives. The
  current `precondition_paths` (`world/__init__.py`) is a hand-maintained
  command-name→paths map — exactly the anti-pattern this model replaces; and
  the gap it leaves is real today: `machine.door` has no "arm shouldn't be in
  the door" precondition (arm position is never consulted when the door
  closes). Declared `reads`/`writes` of world primitives derive both, so the
  check can't be forgotten.

**Implication for us:** `supported_commands()` is the Capability list; the
capability declares its `reads`/`writes` over world primitives; the net's
requirement declares a *capability* (an effect), the device's `_do_issue` is
the *skill*, the `CommandHandle` is the *service*.

## 6. Command/state interfaces (ros_control) and motion planning

- **ros_control** splits a hardware device into **command interfaces** (inputs
  the controller writes) and **state interfaces** (outputs the controller
  reads) — the same seam as our capability list vs `describe_state()`.
- **MoveIt** consumes a *pose goal* (an effect: "hand at pose") and computes the
  joint-space motion; the planner is a separate layer from the device's
  capability. The net asks for an effect; the *how* (trajectory, joint state) is
  the device/skill layer — not the net's concern.
- **PLCopen motion** (`MC_MoveDirect`, `MC_MoveLinear`, `MC_MoveAbsolute`,
  `MC_GearIn`…) is the canonical command vocabulary a real motion device would
  expose, with standard inputs/outputs per verb (`Position`/`Velocity` →
  `Done`/`Busy`/`ErrorID`), and the precedent for "commands differ by
  constraint kind, not by effect."

## 7. State machines that look like ours

- **OPC UA for Machinery** defines device states INIT / IDLE / EXECUTE /
  COMPLETED / ABORTED — a mirror of our command phases (ACCEPTED / RUNNING /
  SUCCEEDED / FAILED / CANCELED), and OPC UA for Robots models an operation-mode
  stack like our `machine`/`arm` capability split. Companion specs include the
  newer Skills (VDMA) — skills as executable capability instances with
  parameters and a state machine — and UA for AAS, which maps the AAS
  Capability/Skill/Service model onto the UA address space.
- **ROS 2 Actions** are the protocol twin of `Device.issue(command) →
  CommandHandle`: goal accepted → feedback stream → terminal result, with
  cancel. Our `DeviceMonitor` awaiting `handle.wait()` is the action client.

## 8. Sensor quality within real: a recovery axis, not a source axis

A real gripper may only know it arrived at either end — so "gripper closed"
during a grasp is *inference from an end position*, not an observation of the
grasp. This is a **quality** concern *within* real (OPC UA: Good / Uncertain /
Bad), orthogonal to the real/simulated source axis. It is a recovery problem
for later, not part of the source model — the source says *who wrote it*, the
quality axis says *how sure the writer is*.

## 9. Scope: fieldbus vs supervisory, and naming the owner

- **Purdue model**: Level 0-1 field devices use deterministic fieldbuses
  (Profinet, EtherCAT, IO-Link); OPC UA/Modbus live at the supervisory layers
  (2-3). OPC UA is not a deterministic fieldbus replacement — relevant when
  choosing how a "real" transport would actually connect.
- **Ownership decisions must be named** (Sheridan, "OPC UA: A Practical Guide"):
  *identify which system owns source-of-truth values* — if a PLC, edge device
  and cloud all believe they own machine state, the model drifts. The
  **architect's test**: if two independent teams model the same machine
  differently, you have a protocol plus assumptions, not a standard.

**Implication for us:** single-writer per state (AGENTS.md); the owner of each
world fact is explicit (the device that wrote it, real or simulated); the panel
is a view, never a second source of truth.

---

### Sources

- W3C WoT Thing Description 1.1/2.0, Thing Model, Binding Templates, WoT
  Architecture — w3.org/TR/wot-thing-description*
- OPC UA Part 81 (UAFX Connecting Devices), Part 82 (Machinery), Part 85
  (Robots), OPC UA for WoT Binding (OPC-10101) — reference.opcfoundation.org
- Köcher, Hildebrandt, Ruskowski, "Mapping of OPC UA FX to AAS and the
  Capability/Skill/Service Model", IEEE ETFA 2024; "Toward a Mapping of
  Capability and Skill Models using AAS" (arxiv)
- ros_control (command/state interfaces), MoveIt, PLCopen motion control
- ROS 2 Actions — docs.ros.org
- Zigbee2MQTT device availability — zigbee2mqtt.io
- Sheridan, "OPC UA: A Practical Guide" (2026) — sheridantech.io
- Event sourcing / CQRS — Fowler, Baeldung; PROV-O (W3C); SLSA/in-toto
