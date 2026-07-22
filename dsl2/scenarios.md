# Edge-case scenarios the PoC doesn't handle yet

## 1. Cross-type transfer produces a bogus net

Atomic transfer between incompatible equipment types (Tray→Tray or CNC→CNC) generates a nonsensical transition because the gripper intermediate places don't cancel correctly.

```python
cell = Cell()
robot = cell.robot(grippers=1)
a = cell.tray("a", parts=1)
b = cell.tray("b")
robot.transfer(a, b)   # silently creates bogus net
cell.run()
```

**Expected:** compile-time error — source output type (raw) does not match dest input type (finished).

## 2. No type checking on transfer(source, dest)

Nothing verifies that the source's output part type matches the destination's input part type. A Tray (raw) → CNC (raw) is fine; CNC (finished) → Tray (finished) is fine. But the compiler doesn't actually check this — it works by accident for natural flows.

```python
cell = Cell()
robot = cell.robot(grippers=1)
cnc_a = cell.cnc("cnc_a")
cnc_b = cell.cnc("cnc_b")
cnc_a.done.tokens = 1   # cnc_a has a finished part
robot.transfer(cnc_a, cnc_b)  # finished→raw, silently weird
cell.run()
```

**Expected:** warn or reject when source output type != dest input type.

## 3. Gripper identity invisible in atomic mode

Atomic transfers cancel all gripper intermediate places. The specific gripper (g1 vs g2) never appears in the net. This prevents gripper-level features like wear tracking or calibration state.

```python
cell = Cell()
robot = cell.robot(grippers=2)  # two grippers declared, both unused
infeed = cell.tray("infeed", 1)
cnc = cell.cnc()
outfeed = cell.tray("outfeed")
robot.transfer(infeed, cnc)  # which gripper?  doesn't appear
cell.net.add(cnc.cycle())
robot.transfer(cnc, outfeed)
cell.run()
```

**Expected:** gripper should appear as a resource in the net transitions, even for atomic operations.

## 4. Deterministic scheduler masks concurrency bugs

First-enabled-wins always picks the same path. Net logic that creates spurious deadlocks with real-world timing may never be discovered.

```python
cell = Cell()
robot = cell.robot(grippers=1)
infeed = cell.tray("infeed", 2)
cnc_a = cell.cnc("cnc_a")
cnc_b = cell.cnc("cnc_b")
outfeed = cell.tray("outfeed")
robot.transfer(infeed, cnc_a)
cell.net.add(cnc_a.cycle())
robot.transfer(cnc_a, outfeed)
robot.transfer(infeed, cnc_b)
cell.net.add(cnc_b.cycle())
robot.transfer(cnc_b, outfeed)
cell.run()
```

**Note:** both parts always go to `cnc_a` because its transfer appears first. A bug that only surfaces when `cnc_b` gets the first part stays hidden.

**Expected:** configurable scheduler (random, round-robin, priority) or at minimum a note that the current scheduler is deterministic.

## 5. No quiescence detection for continuous production

The net terminates when no transitions are enabled. There's no "keep feeding" loop and no quiescence detection (stable state ≠ empty).

```python
cell = Cell()
robot = cell.robot(grippers=1)
infeed = cell.tray("infeed", 3)
cnc = cell.cnc()
outfeed = cell.tray("outfeed")
robot.transfer(infeed, cnc)
cell.net.add(cnc.cycle())
robot.transfer(cnc, outfeed)
cell.run()   # terminates after 3 parts, can't loop
```

**Expected:** some way to mark a tray as "infinite" or add a loop construct that refills it.

## 6. Duplicate transitions from mixed APIs

`transfer(a, b)` and `take(a).to(b)` both compile transitions that claim to move the same part. There's no guard, so both coexist silently.

```python
cell = Cell()
robot = cell.robot(grippers=1)
infeed = cell.tray("infeed", 1)
cnc = cell.cnc()
outfeed = cell.tray("outfeed")
robot.transfer(infeed, cnc)        # uid 1
robot.take(infeed).to(cnc)         # uid 2 — same work!
cell.net.add(cnc.cycle())
robot.transfer(cnc, outfeed)
cell.run()
```

**Expected:** warn or error when the same source/dest pair is addressed by both `transfer` and `take+to`.
