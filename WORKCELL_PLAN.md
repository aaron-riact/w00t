# Workcell control layer — plan (device → world model → UI)

The seam the whole layer converges on:

> `Device.issue(command) → CommandHandle`, with a provenance-based trust
> barrier protecting **real** commands.

The world model is the abstraction for **both** real and simulated devices.
Simulated adapters mark state `DERIVED`; real feedback marks it `OBSERVED`.
The trust barrier refuses a real command whose preconditions touch unobserved
(`DERIVED`) state, unless an operator explicitly overrides it.

---

## Prior art & grounding

Research notes with sources, examples, and per-section implications for this
codebase: see **`INDUSTRY_FINDINGS.md`**. Highlights:

### Coherence groups

The "dependency grouping" question resolves to a *coherence group*: a set of
world state that must stay mutually consistent. The codebase already encodes it
in two places — `Group` (`petri/net.py:133`, visual) and `MacroTransition`
(`petri/net.py:106`, presentational; children fire independently) — and its
deepest form is the AGENTS.md model rule: *a token is "evidence of presence in a
place"; it cannot be in two places at once*. A device is *coherent* when (1) its
capabilities match what the net *declares* (the scenario `devices:` requirement
block), i.e. `is_bound`; and (2) the state it reports agrees with what the world
model believes. The Device panel is where a coherence group becomes visible:
`● bound` / `○ unbound` is exactly *declared ↔ provisioned* coherence. Later,
`mark_observed` from real feedback is how coherence between device-reported and
derived state gets *repaired*.

### Provenance

The trust barrier is provenance-based authorization, not a magic "trusted
device" flag. Prior art: W3C PROV-O (entities / activities / agents with
`wasDerivedFrom` / `wasAttributedTo`) — our `DERIVED`/`OBSERVED`/`override` is a
three-kind PROV slice; data-lineage tooling (OpenLineage, Marquez) that tags
facts with their producing pipeline; and signed-supply-chain provenance
(SLSA / in-toto), where a fact is trusted only if its *chain* is trusted. We
side-step chains: one world model, one writer per fact, and a tiny explicit
override that is *itself* provenance (logged with a reason). A real command
whose preconditions touch `DERIVED` state is refused not because the device is
untrusted, but because the *fact it would rely on* is unverified — the barrier
names the path (`precondition_paths`, `world/__init__.py:162`).

### OPC UA

Closest industrial prior art. UA's Information Model (AddressSpace: objects,
variables, methods) maps almost one-to-one onto our port: *methods* →
`supported_commands()`, *variables* → world state, *object nodes* → `Device`,
and the UA *session / SecureChannel* with re-establishment is exactly the
`Transport` health layer (Layer 2). Companion specs are the precedent for
standard vocabularies: OPC UA for Machinery defines states (INIT / IDLE /
EXECUTE / COMPLETED / ABORTED) that mirror our command phases, and OPC UA for
Robots models an operation-mode stack like our `machine`/`arm` capability split.
A future real adapter is most naturally an OPC UA client; the Device panel is
its AddressSpace browser.

### ROS 2 Actions

`Device.issue(command) → CommandHandle` with `wait()/events()/progress()/
cancel()` is structurally a ROS 2 Action: a goal accepted, a handle that streams
`feedback` and resolves with a terminal `result`. Prior art: the action
server/client lifecycle (accept → execute → succeed/abort), MoveIt motion
requests, and the monitoring UIs (`rqt`, `roslibjs`, foxglove) that show live
goals with progress. `DeviceMonitor` awaiting `handle.wait()` then completing /
failing the phase is the action client standing on the net side
(`petri/server.py:133`). The panel reuses the shape foxglove/rqt use for those
goal lists: identity, active goal + progress bar, last status.

---

## Device treatment, display & connectivity

### How we treat devices

Devices are first-class members of the world model, not sidecars: the net
*declares* capability requirements, the registry *provisions* matching devices,
and the panel is a *view over* `s.devices` + running instances — never a second
source of truth (single-writer rule; the panel cannot drift because it holds no
state). The activity line is derived from the same instances the drill-in card
uses (`phase.command.device_id`), so the two displays cannot disagree.
Capability enumeration is the device's own `supported_commands()`, not a
hard-coded list.

### How we show devices

Each row: identity tag, the *provider* (adapter label — "world model
(simulated)" today, transport/peer later), the bound/provisioned status, a
capability chip per `supported_commands()`, and a live activity line while a
command phase runs. Per-device *internal state* (a future
`Device.describe_state()` — CNC door/chuck, arm pose, gripper width) is the
next increment, shown as a collapsible block in the row. Two things are
deliberately absent, per industry research: **no boolean connectivity badge on
the device** — connectivity is an open per-device *statement* from the
transport layer on a spectrum, reported honestly ("not connection oriented" for
wired IO, "round trips validated" for an active peer), and absent entirely
where there is no transport (simulated); see `INDUSTRY_FINDINGS.md`. No command
issuance from the row either, for now.

### How we manage connectivity

The industry finding (see `INDUSTRY_FINDINGS.md`) is that **connectivity is not
a device attribute** — it belongs to the transport/binding layer. In WoT, a
Thing's connection state lives in its `forms`/protocol bindings, not on the
Thing; in OPC UA, lost contact surfaces as *quality on the value*
(`Bad_NoCommunication` → data goes stale, the device doesn't "disconnect"); an
IO device's "connection" is its fieldbus segment, and its state is its I/O
values. But "no bit" is too coarse — some states are knowable for certain. So
we model connectivity as an **open per-device statement** on a spectrum, not a
boolean:

- wired IO → "impossible to tell, communication is not connection oriented"
  (best later: a timeout error when "IO did not go high within expected time");
- field bus → transport connected but values unverified;
- active peer → "round trips actively working, field data validated, all
  systems expected to respond to active commands."

The statement is produced by the transport/binding layer and reported honestly;
where the concept doesn't exist (simulated devices, wired IO) we say so rather
than inventing a badge. Two axes stay separate and are about the *runtime*, not
the transport:

- **declared ↔ provisioned** (`is_bound`) — a net requirement matched to a
  device whose capabilities satisfy it. This is our existing `provision()`,
  kept **fail-fast** (a declared-but-unsatisfied requirement raises at startup;
  the panel just reflects it).
- **reachability** — the connectedness statement above, surfaced only where a
  real transport exists, manifesting later as *stale values* (quality), not as
  a badge with one meaning. Simulated devices report nothing (there is no
  transport).

Layer 2's `Transport` owns connect / send / recv / reconnect / health when it
arrives and supplies the statement; until then the panel says nothing about
connectivity. The Devices panel gains a **Requirements section**: each
`net.devices` requirement (id + required commands) marked `satisfied` or
`unbound`, making a declared-but-unsatisfied requirement visible *without*
changing failure semantics (session still refuses to start).

### How a connectivity statement is produced

The statement above has three possible sources, in descending order of
authority:

1. **Asserted** — the driver holds positive information: an explicit "device
   not connected", a stack error, a link-down interrupt. Immediate and
   trustworthy.
2. **Attempted** — a command was rejected or timed out. Evidence from a real
   attempt rather than an inference, and nearly as strong.
3. **Inferred from silence** — nothing heard for longer than expected. Weakest,
   and *only meaningful if the device was supposed to be talking.*

Aging out is the fallback, not the mechanism. Silence from a device we poll
hourly is evidence of nothing, so (3) is valid only where there is an
expectation to violate. That makes **cadence** a per-driver declaration
alongside capabilities:

- *pushes at N Hz / subscribes* — silence is meaningful, and the horizon
  derives from the device's own declared rate rather than a global constant
  someone has to tune;
- *polled on demand* — age is a function of our polling policy, not of device
  health; silence says nothing;
- *never reports* — the fire-and-forget baseline. Reachability is genuinely
  unknowable until an attempt fails, and we say so rather than inventing a
  badge.

Two properties stay separate: **age belongs to a fact, reachability belongs to
the channel.** A polled value can be hours old over a perfectly healthy link,
and a 200 ms-old value can have arrived over a link that has since died.
Collapsing them loses the polled case entirely. An explicit "not connected" is
then not a special case bolted on beside the aging rule — it is a fact like any
other (value, source, timestamp) whose *subject* is the channel rather than the
plant, and it flows through the same provenance machinery.

### What may consult it

Nothing load-bearing. Safety does not depend on the statement: whether a device
can be reached is discovered by issuing to it, and the command is refused if it
cannot. Connectivity is therefore a **hint** — permitted to be stale, wrong, or
entirely absent — which is precisely what makes it a pragmatic runtime concern
and not a semantic one.

It follows that connectivity must never reach `enabled_transitions()`.
Enablement is a semantic question about tokens and guards; a liveness hint
entering there would be a lie about what the net means. It belongs instead in
**scheduler choice** — `FirstAvailable` may reasonably skip an enabled
transition whose devices look dead — and in what the operator UI offers.
Enablement is semantic; selection is pragmatic, and the two already sit on
opposite sides of an existing seam.

---

## Status — delivered

| # | What | Commit |
|---|------|--------|
| 1 | Device port (`Command`/`CommandHandle`/`Device`/`Registry`/`provision`), mock + world adapters, net device requirements | `5a98e72`, `2c2007e`, `8e83178`, `98a5412` |
| 2 | Event-driven device execution: command phases, `DeviceMonitor`, session provisioning/dispatch | `6768341` |
| 3 | Drill-in overlay: phase stepper + live device command card | `fff3b1a` |
| 4 | Live Device view panel (client-only: `s.devices` + instance scan) | `5ca7240` |
| — | CLI: `--parts` world/net sync fix; `--machine-duration` demo knob | `00fce9c` |
| 5 | Pick-family device-command projection: `pick`/`pick_part`/`place_held`/`place_done` resolve to `arm.moveL` + `gripperN.grasp` command chains (the world-model plan stays the single source of truth); truthful pre-fire phase display in the graph label and drill-in strip | `965f440`, `250fc50`, `c7b6c1d` |

Full suite: **379 passing**. Branch: `dsl`.

### Follow-ups from the pick projection (documented, not started)

- **Waypoint / sub-pose scene service.** `arm.moveL` currently approximates
  approach + moveLinear + retreat in one command. A real trajectory wants a
  scene service that yields the exact waypoint poses per pickup/placement
  (station/source/output) so a command can carry `{via, target}` poses instead
  of a bare target id. `device/world.py::ARM_TARGETS` and the resolver's
  `MoveTo → arm.moveL` mapping are the seams.
- **Parallel "prepare gripper".** The ideal pick pre-grips with a second gripper
  while the first moves; today the chain is strictly sequential. This needs the
  engine to run concurrent phases (multi-handle), `DeviceMonitor` to track more
  than one in-flight handle per instance, and gripper *jaw-width* state so
  "prepared but not loaded" is a real, displayable state.

### Next increments (device panel — landed after row 4, before Layer 1)

| # | What | Status |
|---|------|--------|
| 5 | Per-device **internal state** in the panel: `Device.describe_state()` hook → `s.devices[].state`, collapsible row block (CNC door/chuck, arm pose, gripper width) | not started |
| 6 | **Requirements section** in the panel: `net.devices` declared id + required capabilities, marked `satisfied` / `unbound` — reflects fail-fast provisioning, never changes it. Declared side already arrives via `s.net.devices` (`net.to_dict`); the panel joins it against `s.devices` | not started |

Both confirmed against the industry model in `INDUSTRY_FINDINGS.md`: state is
device-owned (no central ledger; §1), and connectivity is transport-level so
devices get **no** connected/disconnected badge (§2).

### Next steps — world declaration (`world:` block)

The `world:` block is a **world-model declaration** that also contains drivers —
the part the net uses (transitions cause actions through them). Delivered so
far: drivers-only declaration, parsed into `net.world_spec`, built via
`world/factory.py` (`build_world` / `build_registry` / `build_driver`); the
three torquestation scenarios carry a `world:` block; `machine_tending` stays
engine-only (no world model yet). `devices:` (net requirements, validated by
`provision`) remains untouched for now.

1. **Add passive devices to the world**, with their **constraints** — station /
   source / output / vises as declared world objects (kind + capacity +
   connectivity), completing the world model the `world:` block starts; the
   factory then builds the passive scene from the declaration instead of the
   implied defaults.
2. **Rethink consolidation of the `devices` and `world` blocks** — whether the
   net-side `devices:` requirements list should collapse into `world:`
   capabilities (or be derived from transition `command:` declarations once
   Increment B lands), so there is a single source of truth.

### The gap

The stated target — *real commands behind the trust barrier* — is **not built**.
`world/__init__.py:162` defines `trust_error` and the provenance machinery
(`mark_derived` / `mark_observed` / `override`), unit-tested, but with **zero
call sites** in the runtime. `device/base.py` has no `real` concept and no
transport; there is no real adapter to refuse. The barrier is dormant until a
`real=True` adapter exists. Everything below is that convergence.

---

## Layer 1 — Wire the trust barrier into the device port

**Goal:** the provenance/trust logic actually gates command issuance; a real
adapter refuses on unobserved state and can be unblocked by observing or
overriding.

**Files:**
- `device/base.py`
- `device/world.py`
- `world/__init__.py` (no change expected; check)
- `tests/test_device_world.py`, `tests/test_server.py`

**Changes:**
1. `Device.__init__` gains `is_real: bool = False`, stored as `self.is_real`,
   and surfaced as `provider` stays a label; add `real` to the snapshot device
   entry in `petri/server.py::snapshot()`.
2. Add a `_trust_error(self, command) -> Optional[str]` hook on `Device`
   (default `None`). `issue()` runs it after `_check_command`; a non-`None`
   result fails the handle immediately via the existing `handle._fail(msg)`
   path (same shape as `WorldDevice`'s precondition rejection — a refused
   command is a `FAILED` command, visible as `inst.error` in the UI).
3. `WorldDevice` (subclass of `Device`) implements `_trust_error` only when
   `is_real`: `return trust_error(self.world, real=True, command_name=command.name)`.
   Simulated adapters stay `is_real=False` → never blocked (current behaviour,
   guaranteed by the existing `if not real: return None` in `trust_error`).
4. Real adapters are `WorldDevice(..., is_real=True)` — the precondition +
   provenance gates both live in one path.

**Tests:**
- A `real=True` world adapter refuses `machine.run` while `cnc.machining` is
  `DERIVED` (handle FAILED, message mentions the derived path).
- Same adapter succeeds after `mark_observed(w, "cnc", "machining")`.
- Same adapter succeeds after `override(w, "cnc", "machining", reason=...)`.
- A simulated adapter is never refused under identical state.
- `snapshot()["devices"]` includes `real: bool`.

**Demo:** unit test only (no real transport yet) — refusal is proven in the
runtime, not just as a pure function.

---

## Layer 2 — Transport-backed real adapter

**Goal:** a device that issues commands through an actual I/O channel and
streams feedback that marks world state `OBSERVED` — the first concrete
`real=True` device. Starts as a network/mock-transport so it is runnable with
no hardware, while exercising auth/retry/reconnect (the `base.py` docstring's
"host owns transport connections").

**Files (new unless noted):**
- `device/transport.py` — `Transport` abstraction: `connect()`,
  `send(payload)`, `recv() -> asyncio stream`, reconnect/retry policy,
  health state.
- `device/network.py` — `NetworkDevice(WorldDevice, is_real=True)`:
  maps a command → transport message, waits for ack/feedback, publishes
  progress, and on completion calls `mark_observed(w, ...)` for the paths the
  feedback verifies (e.g. `("cnc", "machining")`, `("arm", "position")`).
- `tests/test_device_network.py` — in-process fake peer (asyncio server)
  asserting: command round-trip, progress events, OBSERVED marking on ack,
  and refusal on unobserved state (Layer 1) before any byte leaves the host.

**Changes:**
1. `NetworkDevice._do_issue` becomes async over the transport (like
   `WorldDevice._drive`), publishing progress and marking observed on
   completion.
2. A `--device transport` CLI/driver mode: `_build_world_phase_driver` swaps
   the simulated registry for a registry whose `machine`/`arm`/`gripper` are
   `NetworkDevice`s pointed at a demo peer (uvicorn-side asyncio task or a
   `--fake-peer` subcommand). `torquestation_condensed` runs to completion
   over the network path with `real=True` enforced.

**Tests / demo:** full scenario completion over the fake transport; a kill-the-
peer mid-run shows reconnect + `FAILED` surfaced via `inst.error`.

---

## Layer 3 — Devices panel: operator verification

**Goal:** (the live Device view from the delivered table is done) operators can
unlock the trust barrier by confirming physical state (`mark_observed`) — the
barrier's human-in-the-loop path.

**Files:**
- `petri/server.py` — `POST /api/observe {path: [..]}`.
- `world/server_driver.py` — `WorldPhaseDriver.observe(*path)` →
  `mark_observed(self.world, *path)`; base `PhaseDriver.observe` no-op.

**Changes:**
1. Observe endpoint resolves a driver hook; world driver marks observed and
   clears any override (`mark_observed` already does both). The refusal state
   then clears live (snapshot re-push).
2. Wire the button through the existing click-delegation pattern; keep the
   confirm-in-details button (manual phases) untouched.

**Tests:** endpoint marks observed on the driver's world; snapshot reflects it;
the drill-in device card / refused error clears on the next run.

**Demo:** with a `--sim-trust` (Layer 5) mode, run machining, watch the command
refused, click "Observe", re-run, it succeeds — the full barrier UX without
hardware.

---

## Layer 4 — Provenance visualization

**Goal:** show *why* a real command is allowed or refused: which world state is
DERIVED vs OBSERVED vs overridden.

**Files:**
- `world/server_driver.py` — `enrich_snapshot` adds `world.provenance` (list
  of `{path, kind, override_reason?}`) from `w.provenance`/`w.overrides`.
- `petri/static/app.js` / `style.css` — small badges per world row
  (vises/machining/arm): DERIVED (amber), OBSERVED (green), overridden (blue).
- Tooltip/row in the device card shows the paths the active command consults
  (`precondition_paths`) and their current provenance.

**Tests:** snapshot carries the provenance map; UI renders badges (node
`--check` + a smoke render assertion if present).

---

## Layer 5 — Sim-side trust testing mode

**Goal:** exercise the refusal/observe UX end-to-end before any hardware.

**Changes:**
- `WorldPhaseDriver(..., trust_sim: bool = False)`: when set, simulated
  adapters behave as `real=True` for the barrier only (report or block;
  default report → log a `TRUST` line so a demo can show refusals without
  blocking a headless run).
- CLI `--sim-trust` flag threads into `_build_world_phase_driver`.

**Tests / demo:** `torquestation_condensed --sim-trust` refuses `machine.run`
until observed; combined with Layer 3 + 4 this is the full demo.

---

## Verification

- `node --check petri/static/app.js`
- `.venv/bin/python -m pytest tests/ -q`
- Headless demo: `python -m petri --scenario torquestation_condensed
  --resolver executor --parts 2 --machine-duration 2` completes (2 → output).
- Layer 5 demo doubles as the operator-facing trust demo.

## Deferred: where a command's duration lives

Parked, not decided. Nothing below blocks the command-phase work — resolved
command phases stall on tick and complete on the device, and the UI already
reads live `command_progress` off the `CommandHandle` (`app.js::instFrac`
branches on `phase_command`), so no duration is consulted on that path today.

Three distinct quantities keep getting conflated:

- **Simulated execution time** — how long a simulated device pretends to take.
  A first-class quantity: it is exactly what happens when the user presses
  simulate. Set globally today by `--arm-duration` / `--gripper-duration`.
- **Real execution time** — not ours to set. Comes back as progress and
  completion on the handle.
- **Expected duration** — what a step *should* cost. Currently nothing
  consumes it (the progress bar uses live handle progress), so it should
  arrive with its first real consumer, most likely a timeout: a `moveL`
  expected to take 4 and still running at 40 is one of the few failures a
  sensorless system can actually detect.

The open question is where simulated time is configured. Leaning toward the
device (i.e. the `world:` block), for two reasons rather than on principle:

- **Annotation count.** Per-transition means ~15–20 phases to annotate across
  the scenarios, and any two transitions moving to the CNC each restate the
  same number. Per-device is one table of four positions (twelve for a full
  from/to matrix).
- **The device knows more.** `WorldDevice` holds a `world` reference, so
  `ArmDevice` can see where it is moving *from* — which a per-transition
  number cannot express, and which is the larger term in travel time. A
  `duration_for(command)` hook over `self._duration`, with a from/to lookup,
  is roughly ten lines and is a table rather than kinematics.

Escape hatch if it turns out to be needed: a phase-level simulated-duration
override, for the case where the same command from the same position takes
different time depending on which transition runs it. No such case has turned
up in the current scenarios, so it is unbuilt.

## Out of scope (separate threads, not this plan)

- `asm/` planner/repair, `dsl/` checker/oracle, `beyond/` async transitions.
- Physical hardware drivers beyond the mock transport.

## Ordering

Layers build in order; each is independently testable and demoable. 1 is the
prerequisite for 2–5. 3 and 4 are pure UI/endpoint work that can land with 1.
5 is the demo glue.
