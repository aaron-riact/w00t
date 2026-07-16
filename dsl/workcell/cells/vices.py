"""Dual-vice CNC tending (the two-op vice-shuttle scenario).

Cell: an infeed tray, a dropoff, a torque station (holds one vice, can
clamp/unclamp), one arm with two part-grippers and a vice fork, and a CNC
with two vice berths — A machines raw -> intermediary, B machines
intermediary -> finished.

The vices are *carrier parts* (cap 1): tokens with identity that other
parts sit inside, moved by the fork with their contents riding along.
They are claimed with_berth so their machine berth stays leased while
they're out at the torque station.

Steady-state cycle k (both special cases fall out of the builder conds):
  service vice A: fork it to torque, unclamp, g1 takes out int_{k-1},
    g2 picks raw_k from infeed and inserts it, clamp, fork back;
  service vice B: fork to torque, unclamp, g2 takes out fin_{k-2},
    g1 inserts int_{k-1} (held since the A-service), clamp, fork back;
  run the machine (rewrites in both vices) while g2 drops fin_{k-2}.
"""

from ..kernel import (
    Cell, Flow, Lock, LockClaim, Move, Par, Part, Place, Prim, Reserve,
    Rewrite, Seq, SlotClaim, Task, TokenClaim,
)


def build_cell(raw_parts: int = 3) -> Cell:
    places = {
        p.name: p
        for p in [
            Place("infeed", cap=9),
            Place("dropoff", cap=9),
            Place("torque", cap=1),
            Place("cnc.A", cap=1),
            Place("cnc.B", cap=1),
            Place("arm.g1", cap=1, parkable=False),
            Place("arm.g2", cap=1, parkable=False),
            Place("arm.fork", cap=1, parkable=False),
        ]
    }
    locks = {
        l.name: l
        for l in [Lock("arm.motion"), Lock("cnc.use"), Lock("torque.use")]
    }
    parts = [
        Part(id=f"raw_{i}", type="raw", place="infeed")
        for i in range(raw_parts)
    ]
    parts += [
        Part(id="vice_A", type="vice", place="cnc.A", cap=1),
        Part(id="vice_B", type="vice", place="cnc.B", cap=1),
    ]
    return Cell(places=places, locks=locks, parts=parts)


# --- tasks -------------------------------------------------------------------

def _vice_to_torque(v: str, berth: str, note: str) -> Task:
    return Task(f"vice_out_{note}", [
        Prim("arm.moveJ", 1.0, "to_machine", needs=("arm.motion",)),
        Prim("arm.fork_engage", 0.4, needs=("arm.motion",)),
        Move(v, src=berth, dst="fork"),
        Prim("arm.moveJ", 1.0, "to_torque", needs=("arm.motion",)),
        Move(v, src="fork", dst="tq"),
        Prim("arm.fork_disengage", 0.4, needs=("arm.motion",)),
    ])


def _vice_to_machine(v: str, berth: str, note: str) -> Task:
    return Task(f"vice_back_{note}", [
        Prim("arm.fork_engage", 0.4, needs=("arm.motion",)),
        Move(v, src="tq", dst="fork"),
        Prim("arm.moveJ", 1.0, "to_machine", needs=("arm.motion",)),
        Move(v, src="fork", dst=berth),
        Prim("arm.fork_disengage", 0.4, needs=("arm.motion",)),
    ])


def _unclamp() -> Prim:
    return Prim("torque.unclamp", 0.8, needs=("torque.use",))


def _clamp() -> Prim:
    return Prim("torque.clamp", 0.8, needs=("torque.use",))


def _remove(p: str, vice_slot: str, g: str, note: str) -> Task:
    return Task(f"remove_{note}", [
        Prim("arm.moveL", 0.3, "engage", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Move(p, src=vice_slot, dst=g),
        Prim("arm.moveL", 0.3, "retract", needs=("arm.motion",)),
    ])


def _insert(p: str, g: str, vice_slot: str, note: str) -> Task:
    return Task(f"insert_{note}", [
        Prim("arm.moveL", 0.3, "engage", needs=("arm.motion",)),
        Prim("arm.open_gripper", 0.2, needs=("arm.motion",)),
        Move(p, src=g, dst=vice_slot),
        Prim("arm.moveL", 0.3, "retract", needs=("arm.motion",)),
    ])


def _pick_raw(p: str, g: str) -> Task:
    return Task("pick_raw", [
        Prim("arm.moveJ", 1.2, "to_infeed", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Move(p, src="infeed", dst=g),
        Prim("arm.moveJ", 1.2, "to_torque", needs=("arm.motion",)),
    ])


def _drop(p: str, g: str, dst: str) -> Task:
    return Task("drop", [
        Prim("arm.moveJ", 1.0, "to_dropoff", needs=("arm.motion",)),
        Prim("arm.open_gripper", 0.2, needs=("arm.motion",)),
        Move(p, src=g, dst=dst),
        Prim("arm.moveJ", 1.0, "freespace", needs=("arm.motion",)),
    ])


# --- the batch flow ------------------------------------------------------------

def vice_batch(n: int = 3, name: str = "vice_batch",
               with_berths: bool = True) -> Flow:
    """Machine n parts through both ops. Cycle k of n+1 machine cycles
    services vice A (when there is a raw part to insert or an intermediary
    to extract) and vice B (from cycle 2), then runs the machine. The
    with_berths=False variant is a seeded bug: the vices' machine berths
    are not leased, so putting a vice *back* has no claimed destination."""
    steps = [Reserve([
        TokenClaim("vA", "vice", "cnc.A", with_berth=with_berths),
        TokenClaim("vB", "vice", "cnc.B", with_berth=with_berths),
        SlotClaim("vAc", carrier="vA"),   # the jaws of each vice
        SlotClaim("vBc", carrier="vB"),
        SlotClaim("tq", ("torque",)),
        SlotClaim("fork", ("arm.fork",)),
        SlotClaim("g1", ("arm.g1",)),
        SlotClaim("g2", ("arm.g2",)),
        LockClaim("arm.motion"),
        LockClaim("cnc.use"),
        LockClaim("torque.use"),
    ])]

    for k in range(1, n + 2):
        # cycle boundary: everything is parked (parts inside vices inside
        # the machine, grippers empty) — a legal rule-3 reserve point
        claims = []
        if k <= n:
            claims.append(TokenClaim(f"raw{k}", "raw", "infeed"))
        if k >= 3:
            claims.append(SlotClaim(f"dropfin{k-2}", ("dropoff",)))
        if claims:
            steps.append(Reserve(claims))

        # --- service vice A: extract int_{k-1}, insert raw_k ---
        steps.append(_vice_to_torque("vA", "vA.berth", f"A{k}"))
        steps.append(_unclamp())
        if k >= 2:
            steps.append(_remove(f"int{k-1}", "vAc", "g1", f"int{k-1}"))
        if k <= n:
            steps.append(_pick_raw(f"raw{k}", "g2"))
            steps.append(_insert(f"raw{k}", "g2", "vAc", f"raw{k}"))
        steps.append(_clamp())
        steps.append(_vice_to_machine("vA", "vA.berth", f"A{k}"))

        # --- service vice B: extract fin_{k-2}, insert int_{k-1} ---
        if k >= 2:
            steps.append(_vice_to_torque("vB", "vB.berth", f"B{k}"))
            steps.append(_unclamp())
            if k >= 3:
                steps.append(_remove(f"fin{k-2}", "vBc", "g2", f"fin{k-2}"))
            steps.append(_insert(f"int{k-1}", "g1", "vBc", f"int{k-1}"))
            steps.append(_clamp())
            steps.append(_vice_to_machine("vB", "vB.berth", f"B{k}"))

        # --- run; drop the finished part in parallel with machining ---
        ops = [Prim("cnc.run", 6.0, f"cycle{k}", needs=("cnc.use",))]
        if k <= n:
            ops.append(Rewrite(f"raw{k}", [(f"int{k}", "int", None)]))
        if k >= 2:
            ops.append(Rewrite(f"int{k-1}", [(f"fin{k-1}", "fin", None)]))
        machining = Seq(ops)
        if k >= 3:
            steps.append(Par([machining, _drop(f"fin{k-2}", "g2", f"dropfin{k-2}")]))
        else:
            steps.append(machining)

    # --- final unload: fin_n is still in vice B ---
    steps.append(Reserve([SlotClaim(f"dropfin{n}", ("dropoff",))]))
    steps.append(_vice_to_torque("vB", "vB.berth", "final"))
    steps.append(_unclamp())
    steps.append(_remove(f"fin{n}", "vBc", "g2", f"fin{n}"))
    steps.append(_clamp())
    steps.append(_vice_to_machine("vB", "vB.berth", "final"))
    steps.append(_drop(f"fin{n}", "g2", f"dropfin{n}"))
    return Flow(name, steps)
