# Principles

What would the user interaction with devices need to be?

There is a kind of conflict in the question. In one sense, devices
should be an invisible detail. In another, they should be transparent as
a part of the system.

Restated: the tension is between devices as invisible details — the
net/state machine is what the user programs — and devices as transparent
parts of the system, because operators must see, control, and override
them: the trust barrier, manual phases, observe/override, connectivity.

These principles are the answer. The whole of it, in one line:

> **Invisible to the author, transparent to the operator — and operator
> interaction is adjudication, never commanding.**

The rest is proof.

`AGENTS.md` is the change discipline — how to change code. This file is
the design: why the code has the shape it is. These judgments are stated
as fact because they are settled; when one stops earning its keep, remove
it. Do not hedge it.

## The device seam

### Invisible to the author, transparent to the operator

Net authors program the *world model*: "pick the part", "machine it".
The executor projects that to `arm.moveL` + `gripper1.grasp`. Devices
are an implementation detail of the model — exactly as invisible as they
should be.

Operators run a physical cell where the model can be *wrong*. Their job
is not to drive devices; it is to adjudicate the moments when model and
reality disagree. Transparency exists for that one job.

The trust barrier is the mechanism that makes the two coexist. Without
it, transparency is either useless — you can see everything, but there
is nothing to do about it — or dangerous: invisible devices you must
simply trust. The barrier converts transparency from *visibility* into
*disagreement detection*: it shows the specific fact that is unverified,
at the moment it matters, with a one-click fix.

### Interaction is adjudication, not commanding

The operator never drives a device. They observe, override, confirm a
manual gate, and look. The moment the UI wants "send a command to a
device" as a normal feature, the design is failing.

The canonical loop: *command refused → the operator sees the derived
path → checks the physical state → clicks Observe → the re-run
succeeds.*

### Adjudication is on world facts, not device protocol

Observe and override act on paths — `cnc.door`, `arm.position` — never
registers, never device vocabulary. The operator's hand reaches through
the device to the world model: they never learn the device's language;
they only confirm or challenge what the model believes.

Show the disagreement — DERIVED vs OBSERVED vs overridden, per path.
Never dump device state and ask the operator to reconcile it in their
head.

### Direct control exists, and still goes through the model

Commissioning and recovery need a pendant — jog, open a door by hand.
It issues the same commands the executor would, through the same world
model, so the single-writer rule holds and the trust barrier still gates
it. Direct control is a mode, not a hole in the model.

### Connectivity is a hint, never a badge

Connectivity is a property of the transport, not the device: an open
statement on a spectrum — "not connection oriented", "round trips
validated" — reported only where a real transport exists. It is never
load-bearing: reachability is discovered by issuing, and the command is
refused if it cannot be reached. Nothing safety-relevant depends on the
health display.

*Enablement is semantic; selection is pragmatic.* Connectivity may
influence scheduler choice; it never enters `enabled_transitions()`.

### Fail fast, before anything moves

A net's declared requirements are validated at provisioning; a command's
preconditions are checked at issue and refused loudly, before any byte
leaves the host. A declared-but-unsatisfied requirement raises at
startup.

## The port

### A command is a stream of events that terminates in a result

`Device.issue(command) → CommandHandle` — status, progress, wait,
cancel. Structurally a ROS 2 Action, an OPC UA method call: the same
shape real industrial control surfaces use.

### The world model is the abstraction for both real and simulated devices

One port, two kinds of adapter. Simulated adapters mark state DERIVED;
real feedback marks it OBSERVED. Provenance — DERIVED / OBSERVED /
override — is a three-kind PROV slice, and the trust barrier refuses a
real command whose preconditions touch unobserved state, unless an
operator explicitly overrides it.

### One writer per fact

The world model is the single source of truth; the panel is a view over
it and cannot drift because it holds no state. Derived state is not
rebuilt — the sole maintainer mutates it in place. A device is coherent
when its capabilities match what the net declares and what it reports
agrees with the model.

### Age belongs to a fact; reachability belongs to the channel

A polled value can be hours old over a healthy link; a 200 ms-old value
can arrive over a link that has since died. Collapse them and you lose
the polled case entirely. An explicit "not connected" is a fact like any
other — value, source, timestamp — whose subject is the channel, not the
plant; it flows through the same provenance machinery.

## Status

Several principles are ahead of the code: the trust barrier has zero
call sites — `Device` has no `is_real`, no `_trust_error` (Layer 1 of
`WORKCELL_PLAN.md`) — and the observe loop is unbuilt (Layer 3). A
principle the code contradicts is a bug, not a license.

## On writing these

A principle is a verdict, not a proposal. If it needs a "however", it is
not settled. If you catch yourself hedging, you are writing an essay —
stop, and state the thing.

A principle begins with the question that made it necessary. The question
shows the confusion instead of hiding it. Most design docs present the
resolution as if there was never any doubt, which is why they read as
administrative — they have erased the thing that made the answer
interesting. Leaving the conflict visible lets the reader feel the
tension, then watch it get taken apart: "see, control, override" enters
the question, and exits as "adjudicate, never command."

The voice is the system's axioms speaking. The rules:

- **Open with the opposition.** The principle is the antithesis:
  *invisible to the author, transparent to the operator*. The prose that
  follows only proves it out.
- **State it as fact.** No "I think", no "perhaps", no "we could". The
  confidence is the content.
- **Land on an instance.** "pick the part" → `arm.moveL` +
  `gripper1.grasp`. An abstraction that floats free for more than a
  sentence is an idea, not a principle.
- **Name what breaks without it.** A principle earns its keep by its
  failure mode: useless, dangerous, a hole in the model, drift.
- **Keep a person in the prose.** Someone checks the physical state,
  clicks Observe, reaches through the device. The operator's hand is a
  better argument than any citation.
- **Be terse.** Short sentences land like verdicts; the em-dash is the
  pivot. Cut every word that administers instead of stating.

**It never:** numbers itself, manages itself ("add a principle when…"),
or leans on authority outside the model — an industry nod is
corroboration, never justification. If it reads like a spec, rewrite it.
If it reads like documentation, delete it and start from the sentence you
would say out loud.
