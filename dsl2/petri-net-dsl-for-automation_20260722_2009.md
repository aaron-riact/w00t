# Petri-net DSL for Automation
> *Last updated: 7/22/2026, 8:09:35 PM*

**You** *(7/22/2026, 6:29:30 PM)*

lets make a succinct petri-net dsl in python for industrial automation.  We are going to have a CNC Machine with a workholding and  a door.  An industrial robot with a gripper.  An infeed tray of raw parts, and an outfeed tray on which the machined parts will be placed

---

**ChatGPT** *(7/22/2026, 6:29:31 PM)*

For industrial automation I'd lean into a DSL that reads more like a wiring diagram than a programming language.

The key idea is:

* **Places** represent state ("door open", "robot holding part").
* **Transitions** represent actions ("open door", "pick part").
* Tokens represent resources (parts, permissions, etc.).
* Guards check PLC/CNC I/O.
* Effects perform commands.

I'd avoid exposing Petri-net terminology to the user most of the time.

For example:

```python
from automation import *

raw_parts      = place(tokens=20)
robot_empty    = place(tokens=1)
robot_holding  = place()
machine_empty  = place(tokens=1)
machine_loaded = place()
finished_parts = place()

pick = transition(
    "Pick Raw",
    raw_parts,
    robot_empty,
    >> robot_holding,
    guard=robot.at_tray & gripper.open,
    action=robot.pick(),
)

load = transition(
    "Load CNC",
    robot_holding,
    machine_empty,
    >> machine_loaded,
    >> robot_empty,
    action=[
        cnc.open_door(),
        robot.load(),
        cnc.close_door(),
    ],
)

machine_cycle = transition(
    "Machine",
    machine_loaded,
    >> machine_loaded,
    guard=cnc.ready,
    action=cnc.start_cycle(),
    complete_when=cnc.cycle_complete,
)

unload = transition(
    "Unload",
    machine_loaded,
    robot_empty,
    >> machine_empty,
    >> robot_holding,
    action=[
        cnc.open_door(),
        robot.unload(),
        cnc.close_door(),
    ],
)

place_finished = transition(
    "Place Finished",
    robot_holding,
    >> robot_empty,
    >> finished_parts,
    action=robot.place_finished(),
)
```

That already looks like a process flow.

---

I think we can make it even more declarative by modelling the *physical resources* separately.

```python
cell = Cell()

cnc = CNC()
robot = Robot()
infeed = Tray(parts=20)
outfeed = Tray()
```

Then define capabilities:

```python
PickRaw = robot.pick(from_=infeed)
LoadCNC = robot.load(cnc)
RunCycle = cnc.machine()
Unload = robot.unload(cnc)
PlaceFinished = robot.place(to=outfeed)
```

Internally those expand into Petri net transitions.

---

A nice industrial extension is **resource places**.

```
DoorClosed
DoorOpen

RobotHome
RobotAtTray
RobotAtMachine

GripperOpen
GripperClosed
```

Then a transition automatically consumes and produces these.

```
OpenDoor

Inputs:
    DoorClosed

Outputs:
    DoorOpen

Action:
    cnc.open_door()
```

This naturally prevents impossible situations like "door simultaneously open and closed."

---

Another thing I'd add is a **recipe syntax**.

Instead of manually creating transitions:

```python
recipe = Sequence(
    robot.pick(infeed),
    robot.load(cnc),
    cnc.machine(),
    robot.unload(cnc),
    robot.place(outfeed),
)
```

which compiles into the Petri net.

---

For industrial automation I'd also distinguish between **logical** and **physical** transitions.

Logical:

```
RobotHoldingPart
    ->
MachineLoaded
```

Physical implementation:

```python
robot.move(machine)
cnc.open_door()
robot.insert()
robot.retract()
cnc.close_door()
```

Changing robots or machines only changes the implementation, not the net.

---

The really interesting opportunity is to make tokens *typed* instead of anonymous.

```python
Part = Token("Part")
Permission = Token("Permission")
Fixture = Token("Fixture")
```

Then places become:

```python
raw_parts = Place[Part](20)
robot = Place[Part]()
machine = Place[Part]()
finished = Place[Part]()
```

The compiler can reject invalid arcs, such as moving a `Permission` token into a `Part` place.

---

Overall, I think the DSL should stay remarkably small. Something like this is close to the "sweet spot":

```python
raw = Place[Part](20)
robot = Place[Part]()
machine = Place[Part]()
finished = Place[Part]()

robot.pick(raw) \
     .then(robot.load(machine)) \
     .then(cnc.cycle()) \
     .then(robot.unload(machine)) \
     .then(robot.place(finished)) \
     .repeat()
```

The user describes *what* the manufacturing cell does in a few readable lines. Under the hood, the DSL expands each high level operation into a safe Petri net with places for door state, robot state, gripper state, machine cycle, interlocks, and all of the concurrency and deadlock guarantees that Petri nets provide.

---

**You** *(7/22/2026, 6:42:58 PM)*

I dont think your `>>` syntax is valid python

---

**ChatGPT** *(7/22/2026, 6:42:59 PM)*

You're right. `>>` can't be used that way. I was borrowing the visual style of other DSLs, but Python won't parse

```python
transition(
    input1,
    input2,
    >> output1,
)
```

without some ugly operator tricks.

For a Python DSL, I'd aim for something that's both legal and immediately obvious.

### Option 1: Explicit `inputs=` / `outputs=` (my favourite)

```python
pick = Transition(
    "Pick",
    inputs=[raw_parts, robot_empty],
    outputs=[robot_holding],
    action=robot.pick,
)
```

Simple, explicit, no magic.

---

### Option 2: Arc syntax

```python
pick = (
    raw_parts
    + robot_empty
    >> Transition("Pick", action=robot.pick)
    >> robot_holding
)
```

Here `>>` is only ever used between objects, which Python supports by overloading `__rshift__`.

---

### Option 3: Builder pattern

```python
pick = (
    Transition("Pick")
        .requires(raw_parts, robot_empty)
        .produces(robot_holding)
        .action(robot.pick)
)
```

Very readable, easy to extend.

---

### Option 4: Functional

```python
pick = transition(
    "Pick",
    consumes=[raw_parts, robot_empty],
    produces=[robot_holding],
    action=robot.pick,
)
```

Probably the least surprising.

---

## I actually think we can go even higher level

Industrial automation already has the notion of *equipment*.

```python
cnc = CNC()
robot = Robot()
infeed = Tray(parts=20)
outfeed = Tray()
```

Then:

```python
recipe = [
    robot.pick(infeed),
    robot.load(cnc),
    cnc.machine(),
    robot.unload(cnc),
    robot.place(outfeed),
]
```

The compiler expands this into perhaps 40-50 Petri net places:

```
DoorClosed
DoorOpen
RobotHome
RobotAtMachine
RobotAtTray
GripperOpen
GripperClosed
MachineEmpty
MachineLoaded
PartInRobot
PartInMachine
...
```

The user never has to write those unless they need to customize the behavior.

---

I think that's the interesting design direction. Use Petri nets as the execution model, but don't force the programmer to think in terms of places and transitions for every operation. Most of the net can be synthesized automatically from higher level operations, while still allowing manual places and transitions for unusual equipment or custom interlocks.

---

**You** *(7/22/2026, 6:49:23 PM)*

ok, but you used robot.load and robot.unload.  how do they differ from robot.place, and robot.pick exactly?

---

**ChatGPT** *(7/22/2026, 6:49:23 PM)*

That's actually an important modeling question. There are two possible interpretations.

## Option 1: They're just aliases (I don't like this)

```python
robot.pick(infeed)
robot.place(outfeed)

robot.pick(cnc)
robot.place(cnc)
```

Then `load` and `unload` are just nicer names:

```python
robot.load(cnc)      == robot.place(cnc)
robot.unload(cnc)    == robot.pick(cnc)
```

The downside is that the semantics are hidden inside `pick()` and `place()`.

---

## Option 2: They are different operations because the machine is an active participant (my preference)

A tray is passive.

```
robot.pick(infeed)

Robot:
    move
    close gripper
    lift
```

The tray doesn't do anything.

A CNC isn't passive.

```
robot.load(cnc)

CNC:
    open door
    verify stopped
    unclamp
Robot:
    insert part
    retract
CNC:
    clamp
    close door
```

Likewise,

```
robot.unload(cnc)

CNC:
    stop
    open door
    unclamp
Robot:
    grip part
    retract
CNC:
    close door
```

So `load()` and `unload()` are not just "place into machine" and "pick from machine". They are *protocols* involving both devices.

---

I think the object model naturally reflects this:

```python
robot.pick(infeed)
robot.place(outfeed)

robot.load(cnc)
robot.unload(cnc)
```

where

* `pick` = acquire from passive source
* `place` = deposit to passive destination
* `load` = execute a machine loading protocol
* `unload` = execute a machine unloading protocol

---

### Even more generally

It might be better to think in terms of **transfer protocols**.

```python
robot.transfer(
    source=infeed,
    destination=cnc,
)
```

The implementation depends on the endpoints.

```
Tray -> CNC
```

expands into

```
pick tray
move
open door
insert
clamp
close door
```

while

```
CNC -> Outfeed
```

expands into

```
open door
unclamp
extract
close door
place tray
```

and

```
Tray -> InspectionStation
```

might become

```
pick
scan barcode
place
```

The robot doesn't need separate verbs for every destination. Each endpoint advertises how it participates in a transfer. In Petri net terms, each resource contributes a fragment of places and transitions to the overall transfer protocol, and the DSL composes those fragments into a single executable net. This scales well as you add more equipment types like washers, CMMs, conveyors, or presses, each with its own loading and unloading behavior without multiplying the robot's API.

---

**You** *(7/22/2026, 6:54:33 PM)*

`transfer` could be good. but we also need to be able to split the two halves of `transfer` so we can interleave operations.  Imagine we have two grippers, and want to swap two parts, and there are only two locations

---

**ChatGPT** *(7/22/2026, 6:54:34 PM)*

Exactly. This is where a Petri net starts to earn its keep.

A `transfer(A, B)` is really shorthand for two separate phases:

1. **Acquire**: remove an object from the source.
2. **Release**: deposit it at the destination.

Between those, the robot owns the token, and *anything* can happen.

For a single gripper, the sugar is fine:

```python
robot.transfer(infeed, cnc)
```

which expands to

```python
robot.acquire(infeed)
robot.release(cnc)
```

But if you want to swap parts, you need the phases exposed.

Suppose the robot has two grippers:

```python
left = robot.gripper("left")
right = robot.gripper("right")
```

Now a swap becomes

```python
left.acquire(cnc)
right.acquire(infeed)

left.release(outfeed)
right.release(cnc)
```

or, if you're literally swapping two machine fixtures:

```python
left.acquire(fixture_a)
right.acquire(fixture_b)

left.release(fixture_b)
right.release(fixture_a)
```

Notice that nowhere have we said "move". Movement is an implementation detail.

---

## The object is the important thing

Another approach is to have `acquire()` return a token representing the workpiece.

```python
part = robot.acquire(infeed)

# inspect
# rotate
# clean
# wait for machine

robot.release(part, cnc)
```

Now the thing being moved has an identity.

For dual grippers:

```python
raw = left.acquire(infeed)
finished = right.acquire(cnc)

left.release(raw, cnc)
right.release(finished, outfeed)
```

That reads almost like a transaction.

---

## Or model the gripper as the place

Since we're building on Petri nets, the gripper itself is naturally a place.

```
Infeed --Acquire--> LeftGripper
CNC    --Acquire--> RightGripper

LeftGripper  --Release--> CNC
RightGripper --Release--> Outfeed
```

Then the DSL becomes

```python
left.take(infeed)
right.take(cnc)

left.put(cnc)
right.put(outfeed)
```

which is almost a one-to-one transcription of the net.

---

### One thing I'd avoid

I wouldn't make `acquire()` return the part object unless your system truly tracks individual part identities. In many industrial cells, the token is just "a workpiece", not serial number 12345. Returning a Python object encourages users to think in terms of object references rather than the underlying Petri net.

Instead, I'd let the gripper *contain* the token. The state lives in the model:

```python
left.take(infeed)
right.take(cnc)

# ...interleave arbitrary operations...

left.put(cnc)
right.put(outfeed)
```

If you later need traceability, you can allow tokens to carry metadata (serial number, recipe, inspection results), but the API doesn't force every workflow to manipulate token objects explicitly.

So I'd lean toward four primitive operations:

```python
gripper.take(source)
gripper.put(destination)

# sugar
gripper.transfer(source, destination)  # take() + put()
```

Everything else, including swapping, buffering, inspection, cleaning, vision alignment, and multi-gripper coordination, naturally emerges from those primitives. The DSL stays compact while still exposing the two phases whenever you need to interleave them.

---

**You** *(7/22/2026, 7:13:34 PM)*

ok, what would gripper.take(source) expand to?

---

**ChatGPT** *(7/22/2026, 7:13:35 PM)*

I think this is where you have to decide the level at which your DSL lives.

I would **not** have `gripper.take()` expand into "move robot, close gripper, retract...". That's already too low-level and becomes robot-specific.

Instead, it should expand into a **Petri net fragment** representing the transfer protocol between the gripper and the source.

For example, if the source is a tray:

```python
left.take(infeed)
```

might expand into something conceptually like

```
InfeedContainsPart
LeftEmpty
RobotAtTray
GripperOpen
    |
    v
TakeFromTray
    |
    +--> LeftHoldingPart
    +--> InfeedContainsPart-1
    +--> GripperClosed
```

where `TakeFromTray` has

- Inputs
  - LeftEmpty
  - RobotAtTray
  - GripperOpen
  - InfeedContainsPart
- Outputs
  - LeftHoldingPart
  - GripperClosed

and the action is simply

```python
robot_driver.take_from_tray(left, infeed)
```

The robot driver is responsible for whatever sequence of motion, force sensing, vision, etc. is required.

---

For a CNC:

```python
left.take(cnc)
```

expands to a *different* fragment:

```
MachineLoaded
DoorClosed
MachineStopped
LeftEmpty
        |
        v
TakeFromMachine
        |
        +--> LeftHoldingPart
        +--> MachineEmpty
```

whose action is

```python
robot_driver.take_from_machine(left, cnc)
```

Again, the implementation knows how to:

- wait for cycle complete
- open door
- unclamp
- extract
- retract
- close door

Those details don't belong in the Petri net.

---

### Better yet: let the source contribute the protocol

Rather than teaching the gripper about every possible source, invert the relationship.

```python
left.take(infeed)
```

becomes internally

```python
infeed.provide(left)
```

while

```python
left.put(cnc)
```

becomes

```python
cnc.accept(left)
```

Now every equipment type supplies its own Petri-net fragment.

For example:

```python
class Tray:

    def provide(self, gripper):
        ...
```

```python
class CNC:

    def provide(self, gripper):
        ...
```

Each returns something like

```python
Transition(
    inputs=[...],
    outputs=[...],
    action=...
)
```

The compiler stitches these fragments together.

---

I think this is a powerful abstraction because it makes equipment **composable**.

A vision station, washer, CMM, pallet, AGV, conveyor, or storage rack can all implement the same two methods:

```python
provide(gripper)
accept(gripper)
```

The robot and gripper never need to know *what* they're interacting with. They simply request a transfer. The equipment defines the preconditions, postconditions, and action for that transfer, and the Petri net naturally composes those pieces into a complete model. That keeps the DSL open for extension without accumulating dozens of verbs like `load`, `unload`, `pick`, `place`, `dock`, `undock`, `insert`, `extract`, and so on.

---

**You** *(7/22/2026, 7:20:28 PM)*

this could work.  now keep in mind that `robot.transfer(infeed, cnc)` requires all the resrouces `robot`, `infeed`, and `cnc` (and an available robot gripper).    But the user may need to express this as `robot.take(infeed)` and later `robot.put(cnc)` and yet still the "cnc available" token (and also the others) needs to be consumed _before_ picking from the infeed because every pick (normally) need to have a clear destination

---

**ChatGPT** *(7/22/2026, 7:20:28 PM)*

Yes. This is the subtle bit where a "nice" imperative API collides with the underlying Petri net semantics.

The user wants to write:

```python
robot.take(infeed)

# lots of things happen...

robot.put(cnc)
```

but the *actual physical operation* requires a reservation graph before the first movement:

```
Robot
  |
  +-- Gripper available
  |
  +-- Source available
  |
  +-- Destination available
```

The robot cannot safely pick the part unless the destination is guaranteed.

So the DSL needs to separate:

1. **Planning / reservation**
2. **Execution**

---

## Idea: `take()` creates a pending transfer

```python
move = robot.take(infeed)
```

doesn't mean "grab immediately".

It means:

> "I intend to acquire a part from here. Find the resources needed to complete this transfer."

The net fragment created is something like:

```
              +----------------+
              | robot available|
              +----------------+
                       |
                       v
infeed part ---> ReserveTransfer ---> cnc available
                                      |
                                      v
                                gripper reserved
```

The transfer is not executable yet.

Then:

```python
move.to(cnc)
```

completes the declaration:

```python
move = robot.take(infeed).to(cnc)
```

Now the compiler knows:

```
Consumes:
    Robot
    Gripper
    Infeed.Part
    CNC.Available

Produces:
    Robot
    Gripper.WithPart
    CNC.Part
```

---

## But we also want interleaving

So maybe:

```python
a = robot.take(infeed)

# some unrelated work

b = robot.take(cnc)

a.to(cnc)
b.to(outfeed)
```

The DSL builds a dependency graph first, then schedules.

---

## Another approach: resource borrowing

`take()` could reserve a destination wildcard:

```python
robot.take(infeed)
```

creates:

```
HoldingPartWithoutDestination
```

but this transition is disabled unless there is a future matching `put()`.

Essentially the Petri net contains a promise:

```
PartInRobot
requires:
    eventually destination token
```

This is more like a transaction system.

---

## I think the cleanest API is probably:

```python
transfer = robot.move(infeed)

# transfer exists but is incomplete

transfer.destination(cnc)

# now it becomes a real Petri-net fragment
```

or:

```python
with robot.transfer(infeed) as t:
    t.destination(cnc)
```

---

There is another industrial automation concept hiding here: **reservation tokens**.

The actual tokens are not just:

```
Part
Robot
Machine
```

but also:

```
ReservedRobot
ReservedGripper
ReservedCNC
ReservedInfeed
```

A transfer first acquires reservations:

```
Reserve:
    Robot
    Gripper
    Source
    Destination

Execute:
    Pick
    Move
    Place

Release:
    Resources
```

This prevents deadlocks.

Example:

Two robots both see a CNC available:

```
Robot A:
 reserve CNC
 reserve pallet

Robot B:
 reserve CNC
 reserve washer
```

The reservation phase prevents both from physically moving into an impossible state.

---

So I think the DSL should have two layers:

### User-facing recipe

```python
part = robot.take(infeed)

# other operations

robot.put(part, cnc)
```

### Compiled Petri net

```
Reserve:
    Robot
    Gripper
    Infeed
    CNC

Acquire:
    Infeed.Part -> Gripper.Part

Transport:
    Gripper.Part

Release:
    Gripper.Part -> CNC.Part
```

The interesting twist is that `take()` is not really a physical action. It is a **promise to acquire**, and the Petri net compiler delays commitment until enough information exists to prove the operation is safe. That feels much closer to how real cells are programmed: first reserve the world, then move the metal.

---

**You** *(7/22/2026, 7:44:28 PM)*

so put together a little example

---

**ChatGPT** *(7/22/2026, 7:44:28 PM)*

Let's make a small but realistic cell DSL. I'll keep the surface syntax clean and show what the compiler *conceptually* builds.

The cell:

- CNC machine with one fixture
- Robot with two grippers
- Infeed tray with raw parts
- Outfeed tray for finished parts

The recipe:

```python
cell = Cell()

robot = Robot(grippers=2)
cnc = CNC()
infeed = Tray(parts=20)
outfeed = Tray()


# Normal production cycle

job = (
    robot.transfer(infeed, cnc)
        .then(cnc.run_cycle())
        .then(robot.transfer(cnc, outfeed))
)

cell.run(job)
```

Nice and compact. But now expose the interleaved case:

```python
# Two grippers swapping parts

raw = robot.take(infeed)
finished = robot.take(cnc)

# At this point nothing has moved yet.
# The compiler knows both operations exist.

raw.put(cnc)
finished.put(outfeed)
```

The important thing is that the first two lines are **declarations of intent**, not immediate robot motions.

---

## What the compiler sees

The first operation:

```python
raw = robot.take(infeed)
```

creates a pending transfer:

```
Transfer A

Source:
    Infeed

Needs:
    Robot
    Gripper
    Infeed.Part
    Destination (unknown)
```

The second:

```python
finished = robot.take(cnc)
```

creates:

```
Transfer B

Source:
    CNC

Needs:
    Robot
    Gripper
    CNC.FinishedPart
    Destination (unknown)
```

Then:

```python
raw.put(cnc)
```

fills in:

```
Transfer A

Destination:
    CNC
```

and:

```python
finished.put(outfeed)
```

fills in:

```
Transfer B

Destination:
    Outfeed
```

Now the net can be generated.

---

## Generated Petri net (simplified)

For Transfer A:

```
             RobotAvailable
                  |
             GripperAvailable
                  |
             CNCAvailable
                  |
Infeed.Part ---- ReserveTransfer
                  |
                  v
             PickFromTray
                  |
                  v
             RobotHoldingPart
                  |
                  v
             PlaceInCNC
                  |
                  v
             CNCLoaded
```

For Transfer B:

```
             CNCFinished
                  |
             ReserveTransfer
                  |
                  v
             PickFromCNC
                  |
                  v
             RobotHoldingPart
                  |
                  v
             PlaceInOutfeed
                  |
                  v
             Outfeed.Part
```

The scheduler then notices that the two transfers need different grippers:

```
LeftGripper:
    Infeed -> CNC

RightGripper:
    CNC -> Outfeed
```

and schedules:

```
1. Reserve both operations

2. Left gripper:
       pick raw part

3. Right gripper:
       pick finished part

4. Left gripper:
       load CNC

5. Right gripper:
       place finished part
```

---

The interesting thing is that the syntax:

```python
robot.take(infeed)
robot.take(cnc)
```

looks sequential, but the resulting Petri net is not. It is a **declaration of a partially ordered plan**. The scheduler is free to execute any enabled transition while respecting resource tokens.

That is probably the sweet spot for this DSL: humans describe manufacturing intent, while the Petri net handles the messy reality of "what can happen simultaneously without two robots trying to occupy the same physical universe." 🙂

---