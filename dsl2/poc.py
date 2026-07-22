#!/usr/bin/env python3
"""Petri-net DSL for Industrial Automation — Proof of Concept"""

from __future__ import annotations
from typing import Callable, Optional


# ═══════════════════════════════════════════════════════════
# Core Petri Net
# ═══════════════════════════════════════════════════════════

class Place:
    def __init__(self, name: str, tokens: int = 0):
        self.name = name
        self.tokens = tokens
    def __str__(self):
        return f"{self.name}({self.tokens})"
    def __repr__(self):
        return str(self)


class Transition:
    def __init__(
        self,
        name: str,
        inputs: list[Place],
        outputs: list[Place],
        action: Optional[Callable[[], None]] = None,
    ):
        self.name = name
        self.inputs = inputs
        self.outputs = outputs
        self.action = action

    @property
    def enabled(self) -> bool:
        return all(p.tokens > 0 for p in self.inputs)

    def fire(self):
        for p in self.inputs:
            p.tokens -= 1
        for p in self.outputs:
            p.tokens += 1
        if self.action:
            self.action()


class Net:
    def __init__(self):
        self.places: list[Place] = []
        self.transitions: list[Transition] = []

    def place(self, name: str, tokens: int = 0) -> Place:
        p = Place(name, tokens)
        self.places.append(p)
        return p

    def add(self, t: Transition):
        self.transitions.append(t)

    def dump(self):
        pad = "  "
        print(f"\n{pad}═══ Petri Net ═══")
        print(f"{pad}Places:")
        for p in self.places:
            tok = "●" if p.tokens else "○"
            print(f"{pad}  {tok} {p.name} ({p.tokens})")
        print(f"{pad}Transitions:")
        for t in self.transitions:
            ins = " ∧ ".join(p.name for p in t.inputs)
            outs = " ∧ ".join(p.name for p in t.outputs)
            print(f"{pad}  ▷ {t.name}")
            print(f"{pad}      {ins}  →  {outs}")

    def run(self, max_steps: int = 50):
        pad = "  "
        print(f"\n{pad}═══ Execute ═══")
        for step in range(max_steps):
            enabled = [t for t in self.transitions if t.enabled]
            if not enabled:
                print(f"{pad}✓ Done ({step} steps)")
                return
            t = enabled[0]
            print(f"{pad}⏺ {t.name}")
            t.fire()
            active = [p for p in self.places if p.tokens > 0]
            print(f"{pad}   → {' · '.join(str(p) for p in active)}")
        print(f"{pad}✗ Stopped after {max_steps} steps")


# ═══════════════════════════════════════════════════════════
# Equipment Protocol
# ═══════════════════════════════════════════════════════════
#
# Each equipment type supplies protocol fragments:
#   provide(gripper)  → (inputs, outputs) for taking FROM it
#   accept(gripper)   → (inputs, outputs) for putting TO it
#
# Grippers have TWO holding places so the net can distinguish
# raw (unmachined) from finished (machined) parts, which
# prevents routing errors.

class Gripper:
    def __init__(self, name: str, net: Net):
        self.name = name
        self.empty = net.place(f"{name}.empty", 1)
        self.holding_raw = net.place(f"{name}.holding_raw", 0)
        self.holding_finished = net.place(f"{name}.holding_finished", 0)


class Equipment:
    name: str
    def provide(self, g: Gripper, net: Net) -> tuple[list[Place], list[Place]]:
        raise NotImplementedError
    def accept(self, g: Gripper, net: Net) -> tuple[list[Place], list[Place], list[Place], list[Place]]:
        """Return (put_inputs, put_outputs, reserve_inputs, reserve_outputs).

        reserve_inputs are added to the *take* transition — they prevent
        picking a part unless the destination is ready to receive it.
        reserve_outputs (if any) are produced by the take.
        """
        raise NotImplementedError


class Tray(Equipment):
    def __init__(self, name: str, net: Net, parts: int = 0):
        self.name = name
        self.parts = net.place(f"{name}.parts", parts)

    def provide(self, g: Gripper, net: Net):
        return [g.empty, self.parts], [g.holding_raw]

    def accept(self, g: Gripper, net: Net):
        return [g.holding_finished], [g.empty, self.parts], [], []


class CNC(Equipment):
    def __init__(self, name: str, net: Net):
        self.name = name
        self.empty = net.place(f"{name}.empty", 1)
        self.accepting = net.place(f"{name}.accepting", 1)
        self.loaded = net.place(f"{name}.loaded", 0)
        self.done = net.place(f"{name}.done", 0)

    def provide(self, g: Gripper, net: Net):
        return [g.empty, self.done], [g.holding_finished, self.empty, self.accepting]

    def accept(self, g: Gripper, net: Net):
        return (
            [g.holding_raw, self.empty],   # put inputs
            [g.empty, self.loaded],         # put outputs
            [self.accepting],               # reserve — take needs this
            [],                              # reserve outputs — consumed, not produced
        )

    def cycle(self) -> Transition:
        n = self.name
        return Transition(f"{n}.cycle", [self.loaded], [self.done])


# ═══════════════════════════════════════════════════════════
# Robot & Cell
# ═══════════════════════════════════════════════════════════

class PendingTake:
    """A take(source) awaiting its to(destination)."""

    _uid = 0

    def __init__(self, cell: Cell, gripper: Gripper, source: Equipment):
        PendingTake._uid += 1
        self.uid = PendingTake._uid
        self.cell = cell
        self.gripper = gripper
        self.source = source
        self.dest: Optional[Equipment] = None
        self._guard: list[Place] = []
        self._release: list[Place] = []

    def to(self, dest: Equipment) -> PendingTake:
        self.dest = dest
        return self

    def guard(self, *places: Place) -> PendingTake:
        self._guard = list(places)
        return self

    def release(self, *places: Place) -> PendingTake:
        self._release = list(places)
        return self

    def _compile(self, net: Net, robot: Place):
        assert self.dest, f"take from {self.source.name} has no destination"
        src_in, src_out = self.source.provide(self.gripper, net)
        dst_in, dst_out, dst_res_in, dst_res_out = self.dest.accept(self.gripper, net)

        net.add(Transition(
            f"{self.uid}.take:{self.source.name}→{self.gripper.name}",
            [robot, *src_in, *dst_res_in, *self._guard],
            [robot, *src_out, *dst_res_out],
        ))
        net.add(Transition(
            f"{self.uid}.put:{self.gripper.name}→{self.dest.name}",
            [robot, *dst_in],
            [robot, *dst_out, *self._release],
        ))


class Robot:
    def __init__(self, cell: Cell, name: str = "robot", grippers: int = 1):
        self.cell = cell
        self.name = name
        self.grippers = [Gripper(f"{name}.g{i+1}", cell.net) for i in range(grippers)]
        self._next = 0

    def take(self, source: Equipment) -> PendingTake:
        g = self.grippers[self._next % len(self.grippers)]
        self._next += 1
        pt = PendingTake(self.cell, g, source)
        self.cell.pending.append(pt)
        return pt

    def transfer(self, source: Equipment, dest: Equipment) -> PendingTake:
        pt = self.take(source)
        pt.to(dest)
        return pt


class Cell:
    def __init__(self):
        self.net = Net()
        self.robot_avail = self.net.place("robot", 1)
        self.pending: list[PendingTake] = []

    def robot(self, name: str = "robot", grippers: int = 1) -> Robot:
        return Robot(self, name, grippers)

    def tray(self, name: str, parts: int = 0) -> Tray:
        return Tray(name, self.net, parts)

    def cnc(self, name: str = "cnc") -> CNC:
        return CNC(name, self.net)

    def run(self, max_steps: int = 50):
        for pt in self.pending:
            pt._compile(self.net, self.robot_avail)
        self.net.dump()
        self.net.run(max_steps)


# ═══════════════════════════════════════════════════════════
# Examples
# ═══════════════════════════════════════════════════════════

def example_simple():
    """Single part through one CNC."""
    cell = Cell()
    robot = cell.robot(grippers=1)
    infeed = cell.tray("infeed", parts=1)
    cnc = cell.cnc()
    outfeed = cell.tray("outfeed")

    robot.transfer(infeed, cnc)
    cell.net.add(cnc.cycle())
    robot.transfer(cnc, outfeed)

    print("═══ 1. Simple: one part through CNC ═══")
    cell.run()


def example_swap():
    """Dual-gripper swap: unload CNC while loading it in one exchange.

    CNC starts with a finished part. One gripper picks raw from
    infeed while the other unloads the finished part — then they
    swap: raw → CNC, finished → outfeed.
    """
    cell = Cell()
    robot = cell.robot(grippers=2)
    infeed = cell.tray("infeed", parts=2)
    cnc = cell.cnc()
    outfeed = cell.tray("outfeed")

    cnc.empty.tokens = 0
    cnc.accepting.tokens = 1
    cnc.done.tokens = 1

    raw = robot.take(infeed)
    finished = robot.take(cnc)
    raw.to(cnc)
    finished.to(outfeed)

    cell.net.add(cnc.cycle())
    robot.transfer(cnc, outfeed)

    print("═══ 2. Dual-Gripper Swap ═══")
    print("    g1: infeed → CNC      (load raw)")
    print("    g2: CNC → outfeed     (place finished)")
    print("    Both grippers move independently; the Petri net")
    print("    resolves concurrency from the token model.")
    cell.run()


def example_two_cncs():
    """Two CNCs, one robot — 2 parts, one per machine."""
    cell = Cell()
    robot = cell.robot(grippers=1)
    infeed = cell.tray("infeed", parts=2)
    cnc_a = cell.cnc("cnc_a")
    cnc_b = cell.cnc("cnc_b")
    outfeed = cell.tray("outfeed")

    robot.transfer(infeed, cnc_a)
    cell.net.add(cnc_a.cycle())
    robot.transfer(cnc_a, outfeed)

    robot.transfer(infeed, cnc_b)
    cell.net.add(cnc_b.cycle())
    robot.transfer(cnc_b, outfeed)

    print("═══ 3. Two CNCs, One Robot ═══")
    print("    infeed(2) → CNC_A / CNC_B → outfeed")
    print("    The single-robot arm serialises movement; both")
    print("    CNCs can run cycles concurrently.")
    cell.run()


def example_dual_cycle():
    """One part, two grippers: G1 loads, G2 unloads."""
    cell = Cell()
    robot = cell.robot(grippers=2)
    infeed = cell.tray("infeed", parts=1)
    cnc = cell.cnc()
    outfeed = cell.tray("outfeed")

    robot.transfer(infeed, cnc)
    cell.net.add(cnc.cycle())
    robot.transfer(cnc, outfeed)

    print("═══ 4. Two Grippers, One Part ═══")
    print("    G1 loads CNC → cycle → G2 unloads to outfeed")
    print("    Demonstrates independent gripper assignment")
    print("    within a single production flow.")
    cell.run()


def example_batch():
    """6 parts through one CNC, one gripper.

    The CNC's *accepting* token prevents take:infeed from
    firing while the machine is loaded/cycling — the robot
    is naturally forced to unload first.  No external lock.
    """
    cell = Cell()
    robot = cell.robot(grippers=1)
    infeed = cell.tray("infeed", parts=6)
    cnc = cell.cnc()
    outfeed = cell.tray("outfeed")

    robot.transfer(infeed, cnc)
    cell.net.add(cnc.cycle())
    robot.transfer(cnc, outfeed)

    print("═══ 5. Batch: 6 parts, one gripper ═══")
    print("    No seq lock — cnc.accepting guards take:infeed,")
    print("    cnc.empty guards put:cnc. Resource tokens")
    print("    prevent the deadlock naturally.")
    cell.run()


def example_batch_dual():
    """6 parts, two grippers — resource tokens handle it all."""
    cell = Cell()
    robot = cell.robot(grippers=2)
    infeed = cell.tray("infeed", parts=6)
    cnc = cell.cnc()
    outfeed = cell.tray("outfeed")

    robot.transfer(infeed, cnc)
    cell.net.add(cnc.cycle())
    robot.transfer(cnc, outfeed)

    print("═══ 6. Batch: 6 parts, two grippers ═══")
    print("    G1 loads, G2 unloads — cnc.accepting and cnc.empty")
    print("    coordinate them without any manual sequencing.")
    cell.run()


if __name__ == "__main__":
    example_simple()
    print()
    print("─" * 56)
    example_swap()
    print()
    print("─" * 56)
    example_two_cncs()
    print()
    print("─" * 56)
    example_dual_cycle()
    print()
    print("─" * 56)
    example_batch()
    print()
    print("─" * 56)
    example_batch_dual()
