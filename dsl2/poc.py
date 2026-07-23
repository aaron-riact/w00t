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
                # FIXME(5): no quiescence detection for continuous
                # production.  If a loop construct is added, "no
                # transitions enabled" ≠ "done".
                print(f"{pad}✓ Done ({step} steps)")
                return
            # FIXME(4): deterministic scheduler (first-enabled-wins)
            # masks concurrency bugs.  Consider random selection or
            # priority-based scheduling to surface races.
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
    def accept(self, g: Gripper, net: Net) -> tuple[list[Place], list[Place]]:
        raise NotImplementedError


class Tray(Equipment):
    def __init__(self, name: str, net: Net, parts: int = 0):
        self.name = name
        self.parts = net.place(f"{name}.parts", parts)

    def provide(self, g: Gripper, net: Net):
        return [g.empty, self.parts], [g.holding_raw]

    def accept(self, g: Gripper, net: Net):
        return [g.holding_finished], [g.empty, self.parts]


class CNC(Equipment):
    def __init__(self, name: str, net: Net):
        self.name = name
        self.idle = net.place(f"{name}.idle", 1)
        self.loaded = net.place(f"{name}.loaded", 0)
        self.done = net.place(f"{name}.done", 0)

    def provide(self, g: Gripper, net: Net):
        return [g.empty, self.done], [g.holding_finished, self.idle]

    def accept(self, g: Gripper, net: Net):
        return [g.holding_raw, self.idle], [g.empty, self.loaded]

    def cycle(self) -> Transition:
        n = self.name
        return Transition(f"{n}.cycle", [self.loaded], [self.done])


# ═══════════════════════════════════════════════════════════
# Robot & Cell
# ═══════════════════════════════════════════════════════════

class PendingTake:
    """A take(source) awaiting its to(destination).

    Atomic (transfer):  compiles to one transition — intermediate
        gripper places cancel out.  Source and destination resources
        are acquired in a single step.  No deadlock because the
        gripper is never exposed as a holding state.

    Split (take+to):    compiles to two transitions.  The gripper
        holds the part between take and put, allowing interleaved
        operations such as the dual-gripper swap.
    """

    _uid = 0

    def __init__(self, cell: Cell, gripper: Gripper, source: Equipment, atomic: bool = False):
        PendingTake._uid += 1
        self.uid = PendingTake._uid
        self.cell = cell
        self.gripper = gripper
        self.source = source
        self.dest: Optional[Equipment] = None
        self._atomic = atomic

    def to(self, dest: Equipment) -> PendingTake:
        self.dest = dest
        return self

    def _compile(self, net: Net, robot: Place):
        assert self.dest, f"take from {self.source.name} has no destination"
        src_in, src_out = self.source.provide(self.gripper, net)
        dst_in, dst_out = self.dest.accept(self.gripper, net)

        if self._atomic:
            # Single transition — gripper intermediate places cancel.
            #
            # FIXME(1): if source.provide and dest.accept use different
            # holding types (e.g. Tray→Tray or CNC→CNC) the cancel
            # won't align and a bogus net is generated.
            #
            # FIXME(2): no type check that source output type (raw /
            # finished) is compatible with dest input type.  Should
            # validate at compile time.
            #
            # TODO(3): gripper identity is erased here (gripper places
            # cancel).  Future features (wear tracking, calibration)
            # need gripper-level state in the net.
            ins = list(src_in) + list(dst_in)
            outs = list(src_out) + list(dst_out)
            i = 0
            while i < len(ins):
                if ins[i] in outs:
                    outs.remove(ins[i])
                    ins.pop(i)
                else:
                    i += 1
            net.add(Transition(
                f"{self.uid}.xfer:{self.source.name}→{self.dest.name}",
                [robot, *ins],
                [robot, *outs],
            ))
        else:
            net.add(Transition(
                f"{self.uid}.take:{self.source.name}→{self.gripper.name}",
                [robot, *src_in],
                [robot, *src_out],
            ))
            net.add(Transition(
                f"{self.uid}.put:{self.gripper.name}→{self.dest.name}",
                [robot, *dst_in],
                [robot, *dst_out],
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
        g = self.grippers[self._next % len(self.grippers)]
        self._next += 1
        pt = PendingTake(self.cell, g, source, atomic=True)
        pt.to(dest)
        self.cell.pending.append(pt)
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
        # FIXME(6): no guard against duplicate transitions.  If the
        # user mixes transfer(infeed, cnc) and take(infeed).to(cnc)
        # both compile into the net, creating two transitions that
        # claim to move the same part.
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

    cnc.idle.tokens = 0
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
    """6 parts through one CNC — atomic transfers prevent deadlock."""

    cell = Cell()
    robot = cell.robot(grippers=1)
    infeed = cell.tray("infeed", parts=6)
    cnc = cell.cnc()
    outfeed = cell.tray("outfeed")

    robot.transfer(infeed, cnc)
    cell.net.add(cnc.cycle())
    robot.transfer(cnc, outfeed)

    print("═══ 5. Batch: 6 parts, one gripper ═══")
    print("    Atomic xfer: infeed.parts+cnc.idle → cnc.loaded")
    print("    No intermediate gripper-holding state,")
    print("    so the deadlock path doesn't exist.")
    cell.run()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("examples", nargs="*", type=int,
                        help="example numbers to run (default: all)")
    args = parser.parse_args()

    examples = [
        (1, example_simple,     "Simple: one part through CNC"),
        (2, example_swap,       "Dual-Gripper Swap"),
        (3, example_two_cncs,   "Two CNCs, One Robot"),
        (4, example_dual_cycle, "Two Grippers, One Part"),
        (5, example_batch,      "Batch: 6 parts, one gripper"),
    ]

    if args.examples:
        seen = set()
        for n in args.examples:
            match = [e for e in examples if e[0] == n]
            if match:
                fn = match[0][1]
                if fn not in seen:
                    fn()
                    seen.add(fn)
                if n != args.examples[-1]:
                    print()
                    print("─" * 56)
            else:
                print(f"unknown example {n}")
    else:
        for i, (n, fn, _) in enumerate(examples):
            fn()
            if i < len(examples) - 1:
                print()
                print("─" * 56)
