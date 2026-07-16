"""The DESIGN.md worked example as an embedded-DSL program.

One arm (two grippers), one CNC, raw tray in, finished tray out, parts
catcher. one_cycle(): pick -> load -> op1 (rewrite raw -> refA + refB)
-> unload -> put both outputs.
"""

from ..kernel import (
    AwaitEvent, Cell, Flow, Lock, LockClaim, Move, Par, Part, Place, Prim,
    Release, Reserve, Rewrite, Seq, SlotClaim, Task, TokenClaim,
)

GRIPPERS = ("arm.g1", "arm.g2")


def build_cell(raw_parts: int = 12, tray_out_cap: int = 24,
               chuck_sensed: bool = False) -> Cell:
    places = {
        p.name: p
        for p in [
            Place("tray_raw", cap=12),
            Place("tray_out", cap=tray_out_cap),
            Place("catcher", cap=4),
            Place("staging", cap=1),   # parkable buffer next to the CNC
            Place("shipped", cap=99),  # where the operator carries finished parts
            Place("arm.g1", cap=1, parkable=False),
            Place("arm.g2", cap=1, parkable=False),
            Place("cnc.chuck", cap=1, sensed=chuck_sensed),
        ]
    }
    locks = {l.name: l for l in [Lock("arm.motion"), Lock("cnc.use")]}
    parts = [
        Part(id=f"raw_{i:02d}", type="raw", place="tray_raw")
        for i in range(raw_parts)
    ]
    return Cell(places=places, locks=locks, parts=parts)


# --- tasks ----------------------------------------------------------------
# Arguments are ctx binding names, so tasks are reusable across claims.

def pick(p: str, g: str, approach: float = 1.5) -> Task:
    """`approach` models how far away the raw tray is — the travel time of
    the approach move. Used by M3 to measure when a staging buffer pays."""
    return Task("pick", [
        Par([
            Prim("arm.set_width", 0.3, "grasp_width"),
            Prim("arm.moveJ", approach, "above_tray", needs=("arm.motion",)),
        ]),
        Prim("arm.moveL", 0.5, "hover", needs=("arm.motion",)),
        Prim("arm.moveL", 0.3, "pick_pose", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Move(p, src="tray_raw", dst=g),
        Prim("arm.moveL", 0.3, "clear_neighbors", needs=("arm.motion",)),
        Prim("arm.moveJ", 1.0, "freespace", needs=("arm.motion",)),
    ])


def _retract_and_close_door() -> Par:
    """Retract to freespace while the door closes — but the door may only
    start once the arm has emitted !clear_of_door."""
    return Par([
        Seq([
            Prim("arm.moveL", 0.4, "retract_from_chuck",
                 needs=("arm.motion",), emits="clear_of_door"),
            Prim("arm.moveJ", 1.0, "freespace", needs=("arm.motion",)),
        ]),
        Seq([
            AwaitEvent("clear_of_door"),
            Prim("cnc.door_close", 1.0, needs=("cnc.use",)),
        ]),
    ])


def load(p: str, g: str, c: str) -> Task:
    return Task("load", [
        Prim("cnc.door_open", 1.0, needs=("cnc.use",)),
        Prim("arm.moveJ", 1.2, "into_cnc", needs=("arm.motion",)),
        Prim("arm.moveL", 0.4, "to_chuck", needs=("arm.motion",)),
        Prim("cnc.chuck_close", 0.5, needs=("cnc.use",)),
        Prim("arm.open_gripper", 0.2, needs=("arm.motion",)),
        Move(p, src=g, dst=c),
        _retract_and_close_door(),
    ])


def op1(p: str, a: str, b: str, cb: str, machining: float = 8.0) -> Task:
    """Machine the raw part: p becomes refined part `a` (in the chuck,
    reusing p's slot) and offcut `b` (in the catcher, via claim `cb`)."""
    return Task("op1", [
        Prim("cnc.run", machining, "OP1", needs=("cnc.use",)),
        Rewrite(consume=p, outputs=[(a, "refA", None), (b, "refB", cb)]),
    ])


def unload(a: str, c: str, g: str) -> Task:
    return Task("unload", [
        Prim("cnc.door_open", 1.0, needs=("cnc.use",)),
        Prim("arm.moveJ", 1.2, "into_cnc", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Prim("cnc.chuck_open", 0.5, needs=("cnc.use",)),
        Move(a, src=c, dst=g),
        _retract_and_close_door(),
    ])


def pick_catcher(b: str, g: str) -> Task:
    return Task("pick_catcher", [
        Prim("arm.moveJ", 1.0, "above_catcher", needs=("arm.motion",)),
        Prim("arm.moveL", 0.4, "catcher_pose", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Move(b, src="catcher", dst=g),
        Prim("arm.moveJ", 1.0, "freespace", needs=("arm.motion",)),
    ])


def put(part: str, g: str, dst: str) -> Task:
    return Task("put", [
        Prim("arm.moveJ", 1.0, "above_tray_out", needs=("arm.motion",)),
        Prim("arm.moveL", 0.4, "place_pose", needs=("arm.motion",)),
        Prim("arm.open_gripper", 0.2, needs=("arm.motion",)),
        Move(part, src=g, dst=dst),
        Prim("arm.moveL", 0.4, "retract", needs=("arm.motion",)),
    ])


# --- flows -----------------------------------------------------------------

def one_cycle(name: str = "one_cycle", approach: float = 1.5,
              machining: float = 8.0) -> Flow:
    return Flow(name, [
        # Segment 1: tray_raw -> chuck. Claims cover exactly this segment,
        # plus the catcher slot op1's rewrite output needs.
        Reserve([
            TokenClaim("p", "raw", "tray_raw"),
            SlotClaim("g", GRIPPERS),
            SlotClaim("c", ("cnc.chuck",)),
            SlotClaim("cb", ("catcher",)),
            LockClaim("arm.motion"),
            LockClaim("cnc.use"),
        ]),
        pick("p", "g", approach),
        load("p", "g", "c"),
        Release(["arm.motion", "g"]),  # arm + gripper free while machining

        op1("p", "a", "b", "cb", machining),

        # Segment 2: chuck/catcher -> tray_out. Both parts are parked, so
        # re-reserving here is safe; output slots claimed only now — if
        # tray_out were full, the part would wait in the chuck (backpressure).
        Reserve([
            SlotClaim("ga", GRIPPERS),
            SlotClaim("gb", GRIPPERS),
            SlotClaim("oa", ("tray_out",)),
            SlotClaim("ob", ("tray_out",)),
            LockClaim("arm.motion"),
        ]),
        unload("a", "c", "ga"),
        Release(["c", "cnc.use"]),  # chuck + machine free while we sort trays
        put("a", "ga", "oa"),
        pick_catcher("b", "gb"),
        put("b", "gb", "ob"),
    ])


def one_cycle_missing_chuck_claim() -> Flow:
    """Seeded bug: picks a part with nowhere to put it. The runtime refuses
    the load; the static checker rejects it before anything moves."""
    flow = one_cycle("one_cycle_missing_chuck_claim")
    reserve = flow.steps[0]
    reserve.claims = [c for c in reserve.claims
                      if not (isinstance(c, SlotClaim) and c.bind == "c")]
    return flow


# --- two-op flow with a flip: the claim-scope case ------------------------

def machine_op(program: str, consume: str, produce: str, ptype: str,
               dur: float = 6.0) -> Task:
    """Run a program on whatever sits in the chuck; the part transforms in
    place (reusing the consumed part's chuck lease)."""
    return Task(f"machine_{program}", [
        Prim("cnc.run", dur, program, needs=("cnc.use",)),
        Rewrite(consume, [(produce, ptype, None)]),
    ])


def flip(p: str, c: str, g: str) -> Task:
    """Take the part out of the chuck, reorient, put it back. Only legal
    while the chuck lease `c` is still held — the claim-scope rule."""
    return Task("flip", [
        Prim("cnc.door_open", 1.0, needs=("cnc.use",)),
        Prim("arm.moveJ", 1.2, "into_cnc", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Prim("cnc.chuck_open", 0.5, needs=("cnc.use",)),
        Move(p, src=c, dst=g),          # lease c is now empty but still held
        Prim("arm.reorient", 1.5, "flip_180", needs=("arm.motion",)),
        Prim("arm.moveL", 0.3, "to_chuck", needs=("arm.motion",)),
        Prim("cnc.chuck_close", 0.5, needs=("cnc.use",)),
        Prim("arm.open_gripper", 0.2, needs=("arm.motion",)),
        Move(p, src=g, dst=c),          # re-enters under the same lease
        Prim("arm.moveL", 0.4, "retract_from_chuck", needs=("arm.motion",)),
    ])


def two_ops(name: str = "two_ops", release_chuck_early: bool = False) -> Flow:
    """op1 -> flip -> op2 on one chuck. The chuck lease is held across all
    three visits, so the whole block is a single claim scope. The
    `release_chuck_early` variant drops the lease after op1 — the exact run
    that could strand the flipped part mid-air; the checker must reject it."""
    steps = [
        Reserve([
            TokenClaim("p", "raw", "tray_raw"),
            SlotClaim("g", GRIPPERS),
            SlotClaim("c", ("cnc.chuck",)),
            SlotClaim("o", ("tray_out",)),
            LockClaim("arm.motion"),
            LockClaim("cnc.use"),
        ]),
        pick("p", "g"),
        load("p", "g", "c"),
        machine_op("OP1", "p", "p1", "refI"),
    ]
    if release_chuck_early:
        steps.append(Release(["c"]))
    steps += [
        flip("p1", "c", "g"),
        machine_op("OP2", "p1", "p2", "refF"),
        unload("p2", "c", "g"),
        put("p2", "g", "o"),
    ]
    return Flow(name, steps)


# --- staged pipeline variant (M3) -------------------------------------------

def stage(p: str, g: str, s: str) -> Task:
    return Task("stage", [
        Prim("arm.moveJ", 1.0, "above_staging", needs=("arm.motion",)),
        Prim("arm.moveL", 0.4, "staging_pose", needs=("arm.motion",)),
        Prim("arm.open_gripper", 0.2, needs=("arm.motion",)),
        Move(p, src=g, dst=s),
        Prim("arm.moveL", 0.4, "retract", needs=("arm.motion",)),
    ])


def unstage(p: str, s: str, g: str) -> Task:
    return Task("unstage", [
        Prim("arm.moveJ", 1.0, "above_staging", needs=("arm.motion",)),
        Prim("arm.moveL", 0.4, "staging_pose", needs=("arm.motion",)),
        Prim("arm.grasp", 0.2, needs=("arm.motion",)),
        Move(p, src=s, dst=g),
        Prim("arm.moveJ", 1.0, "freespace", needs=("arm.motion",)),
    ])


def one_cycle_staged(name: str = "one_cycle_staged", approach: float = 1.5,
                     machining: float = 8.0) -> Flow:
    """Like one_cycle, but the raw part is parked on the staging buffer
    first. The pick can then happen while another flow's part is machining
    (neither chuck claim nor cnc lock is needed to reach a parkable place),
    at the cost of an extra stage/unstage handling pair."""
    return Flow(name, [
        Reserve([
            TokenClaim("p", "raw", "tray_raw"),
            SlotClaim("g", GRIPPERS),
            SlotClaim("s", ("staging",)),
            LockClaim("arm.motion"),
        ]),
        pick("p", "g", approach),
        stage("p", "g", "s"),
        Release(["arm.motion", "g"]),

        Reserve([
            SlotClaim("g2", GRIPPERS),
            SlotClaim("c", ("cnc.chuck",)),
            SlotClaim("cb", ("catcher",)),
            LockClaim("arm.motion"),
            LockClaim("cnc.use"),
        ]),
        unstage("p", "s", "g2"),
        Release(["s"]),
        load("p", "g2", "c"),
        Release(["arm.motion", "g2"]),

        op1("p", "a", "b", "cb", machining),

        Reserve([
            SlotClaim("ga", GRIPPERS),
            SlotClaim("gb", GRIPPERS),
            SlotClaim("oa", ("tray_out",)),
            SlotClaim("ob", ("tray_out",)),
            LockClaim("arm.motion"),
        ]),
        unload("a", "c", "ga"),
        Release(["c", "cnc.use"]),
        put("a", "ga", "oa"),
        pick_catcher("b", "gb"),
        put("b", "gb", "ob"),
    ])


def drain(name: str = "drain", carry_dur: float = 2.0) -> Flow:
    """The operator (or an AMR) empties the output tray: one refA and one
    refB carried to 'shipped'. Blocks until both parts exist — the external
    sink that lets backpressure resolve."""
    return Flow(name, [
        Reserve([
            TokenClaim("da", "refA", "tray_out"),
            TokenClaim("db", "refB", "tray_out"),
            SlotClaim("sa", ("shipped",)),
            SlotClaim("sb", ("shipped",)),
        ]),
        Task("carry", [
            Prim("operator.carry", carry_dur, "refA"),
            Move("da", src="tray_out", dst="sa"),
            Prim("operator.carry", carry_dur, "refB"),
            Move("db", src="tray_out", dst="sb"),
        ]),
    ])


# --- more seeded bugs for the checker --------------------------------------

def pick_then_reserve() -> Flow:
    """Seeded bug (rule 3): grabs a part, then blocks on a reserve with the
    part mid-air in the gripper — the classic wedgeable wait. Runtime may
    get lucky (nothing contends); the checker must flag it regardless."""
    return Flow("pick_then_reserve", [
        Reserve([
            TokenClaim("p", "raw", "tray_raw"),
            SlotClaim("g", GRIPPERS),
            SlotClaim("c", ("cnc.chuck",)),
            LockClaim("arm.motion"),
        ]),
        pick("p", "g"),
        Reserve([LockClaim("cnc.use")]),  # part in gripper: unsafe wait
        load("p", "g", "c"),
    ])


def await_without_emit() -> Flow:
    """Seeded bug: an await with no emitter in its task — guaranteed wedge."""
    return Flow("await_without_emit", [
        Reserve([LockClaim("arm.motion")]),
        Task("lonely", [
            Par([
                Seq([Prim("arm.moveJ", 1.0, "a", needs=("arm.motion",))]),
                Seq([
                    AwaitEvent("clear_of_door"),
                    Prim("arm.moveJ", 1.0, "b", needs=("arm.motion",)),
                ]),
            ]),
        ]),
    ])
