"""Discrete-event executor for the embedded workcell DSL.

Interprets Flow step trees on simulated time. Enforces at runtime what the
static checker (check.py) proves ahead of time:
  - prims must hold their `needs` locks,
  - a Move/Rewrite destination must be a held, empty slot lease,
  - Reserve is atomic (all-or-nothing, blocks until satisfiable),
  - a state where blocked flows can never progress raises Wedged.

Slot claims are leases: moving a part out of a leased place empties the
lease but keeps it held (capacity stays reserved for this flow — the flip
case). Leases free on explicit Release or at flow end.
"""

from __future__ import annotations

import heapq
from collections import deque
from dataclasses import dataclass

from .kernel import (
    AwaitEvent, Cell, Emit, Flow, HeldSlot, LockClaim, Move, Par, Part,
    Prim, Release, Reserve, Rewrite, Seq, SlotClaim, Task, TokenClaim,
)


class ClaimError(Exception):
    pass


class LockError(Exception):
    pass


class Wedged(Exception):
    pass


@dataclass
class Record:
    """One completed prim on the timeline."""
    start: float
    end: float
    flow: str
    path: str  # e.g. "one_cycle/unload/arm.moveL[retract_from_chuck]"


@dataclass(frozen=True)
class JEntry:
    """One write-ahead journal record.

    kind: reserve | release | intent | done | end
    sid:  structural id of the step — its index path in the flow's step
          tree, stable across runs, so a resumed run can match entries to
          steps regardless of timing.
    op:   prim | move | rewrite (for intent/done entries)
    """
    kind: str
    flow: str
    sid: tuple
    op: str = ""
    data: dict = None


@dataclass
class LockEvent:
    time: float
    lock: str
    action: str  # "acquire" | "release"
    flow: str


class Scope:
    """Event namespace, one per Task instance."""

    def __init__(self):
        self.flags: set[str] = set()
        self.waiters: dict[str, list] = {}


class FlowRun:
    def __init__(self, flow: Flow):
        self.flow = flow
        self.ctx: dict = {}      # bind name -> Part | HeldSlot
        self.locks: set[str] = set()
        self.slots: list[HeldSlot] = []
        self.done = False

    def __repr__(self):
        return f"<FlowRun {self.flow.name}>"


class _Runner:
    """One executing strand (a flow's main strand, or a Par branch)."""

    def __init__(self, gen, fr: FlowRun, parent: "_Runner | None" = None):
        self.gen = gen
        self.fr = fr
        self.parent = parent
        self.pending = None  # value sent into the generator on resume
        self.children = 0


class Sim:
    def __init__(self, cell: Cell):
        self.cell = cell
        self.now = 0.0
        self.timeline: list[Record] = []
        self.lock_log: list[LockEvent] = []
        self._lock_holder: dict[str, FlowRun | None] = {
            name: None for name in cell.locks
        }
        self._heap: list = []        # (time, seq, runner)
        self._seq = 0
        self._ready: deque = deque()
        self._reserve_q: list = []   # (runner, claims)
        self._event_blocked = 0
        self._known_runs: set[FlowRun] = set()
        self.journal: list[JEntry] = []
        self._skip: set = set()  # (flow, sid) already done in a prior journal

    # -- public -----------------------------------------------------------

    def run(self, flows: list[Flow], journal: list[JEntry] | None = None) -> list[FlowRun]:
        """Execute flows to completion. Pass a prior (recovered) `journal`
        to resume: its effects are replayed onto the cell, and steps it
        records as done are skipped by the interpreter."""
        assert len({f.name for f in flows}) == len(flows), "flow names must be unique"
        by_name = {f.name: FlowRun(f) for f in flows}
        ended: set[str] = set()
        if journal:
            self._replay(journal, by_name)
            self._skip = {
                (e.flow, e.sid)
                for e in journal
                if e.kind in ("reserve", "release", "done")
            }
            ended = {e.flow for e in journal if e.kind == "end"}
        runs = []
        for f in flows:
            fr = by_name[f.name]
            runs.append(fr)
            if f.name in ended:
                fr.done = True
                continue
            gen = self._exec(Seq(f.steps), fr, Scope(), f.name, ())
            self._ready.append(_Runner(gen, fr))
        while True:
            if self._ready:
                self._step(self._ready.popleft())
            elif self._heap:
                t, _, r = heapq.heappop(self._heap)
                self.now = t
                self._step(r)
            elif self._reserve_q or self._event_blocked:
                raise Wedged(self._wedge_report())
            else:
                break
        return runs

    def _cap_of(self, name: str) -> int:
        """Capacity of a static place or of a carrier part (by id)."""
        if name in self.cell.places:
            return self.cell.places[name].cap
        carrier = next(
            (p for p in self.cell.parts if p.id == name and p.cap > 0), None
        )
        if carrier is None:
            raise ClaimError(f"unknown place or carrier '{name}'")
        return carrier.cap

    def free_capacity(self, place: str) -> int:
        """cap - uncovered occupants - active leases.

        Every active lease is one reserved unit whether or not a part sits
        in it; parts covered by a lease are counted via the lease, parts
        with no lease (e.g. initial tray stock) count on their own.
        Works for static places and carrier parts alike."""
        cap = self._cap_of(place)
        leases = [
            s
            for fr in self._all_flow_runs()
            for s in fr.slots
            if s.place == place and not s.released
        ]
        covered = {id(s.occupant) for s in leases if s.occupant is not None}
        uncovered = sum(
            1 for part in self.cell.parts_at(place) if id(part) not in covered
        )
        return cap - uncovered - len(leases)

    # -- scheduler core -----------------------------------------------------

    def _step(self, r: _Runner):
        try:
            req = r.gen.send(r.pending)
        except StopIteration:
            self._finish(r)
            return
        r.pending = None
        kind = req[0]
        if kind == "wait":
            self._seq += 1
            heapq.heappush(self._heap, (self.now + req[1], self._seq, r))
        elif kind == "await":
            _, scope, name = req
            if name in scope.flags:
                self._ready.append(r)
            else:
                scope.waiters.setdefault(name, []).append(r)
                self._event_blocked += 1
        elif kind == "spawn":
            gens = req[1]
            r.children = len(gens)
            for g in gens:
                self._ready.append(_Runner(g, r.fr, parent=r))
        elif kind == "reserve":
            claims = req[1]
            bindings = self._try_reserve(r.fr, claims)
            if bindings is not None:
                r.pending = bindings
                self._ready.append(r)
            else:
                self._reserve_q.append((r, claims))
        else:  # pragma: no cover
            raise TypeError(f"unknown request {req!r}")

    def _finish(self, r: _Runner):
        if r.parent is not None:
            r.parent.children -= 1
            if r.parent.children == 0:
                self._ready.append(r.parent)
        else:
            self._end_flow(r.fr)

    def _end_flow(self, fr: FlowRun):
        fr.done = True
        self.journal.append(JEntry("end", fr.flow.name, (), "", {}))
        for name in sorted(fr.locks):
            self._lock_holder[name] = None
            self.lock_log.append(LockEvent(self.now, name, "release", fr.flow.name))
        fr.locks.clear()
        for s in fr.slots:
            s.released = True
            s.occupant = None  # any occupant stays put, now uncovered
        for p in self.cell.parts:
            if p.claimed_by is fr:
                p.claimed_by = None
        self._retry_reserves()

    def _all_flow_runs(self):
        seen = set()
        for r in self._ready:
            seen.add(r.fr)
        for _, _, r in self._heap:
            seen.add(r.fr)
        for r, _ in self._reserve_q:
            seen.add(r.fr)
        return seen | self._known_runs

    # -- interpreter ----------------------------------------------------------

    def _skipped(self, fr: FlowRun, sid: tuple) -> bool:
        return (fr.flow.name, sid) in self._skip

    def _exec(self, step, fr: FlowRun, scope: Scope, path: str, sid: tuple):
        name = fr.flow.name
        if isinstance(step, Seq):
            for i, s in enumerate(step.steps):
                yield from self._exec(s, fr, scope, path, sid + (i,))
        elif isinstance(step, Task):
            yield from self._exec(
                Seq(step.body), fr, Scope(), f"{path}/{step.name}", sid
            )
        elif isinstance(step, Par):
            gens = [
                self._exec(b, fr, scope, f"{path}/par{i}", sid + (i,))
                for i, b in enumerate(step.branches)
            ]
            yield ("spawn", gens)
        elif isinstance(step, Prim):
            if self._skipped(fr, sid):
                if step.emits:  # completed pre-crash; re-fire for waiters
                    self._emit(scope, step.emits)
                return
            for lk in step.needs:
                if lk not in fr.locks:
                    raise LockError(
                        f"{path}/{step.label}: needs lock '{lk}' "
                        f"not held by flow '{name}'"
                    )
            self.journal.append(
                JEntry("intent", name, sid, "prim", {"label": step.label})
            )
            t0 = self.now
            yield ("wait", step.dur)
            self.timeline.append(
                Record(t0, self.now, name, f"{path}/{step.label}")
            )
            self.journal.append(
                JEntry("done", name, sid, "prim", {"label": step.label})
            )
            if step.emits:
                self._emit(scope, step.emits)
        elif isinstance(step, AwaitEvent):
            yield ("await", scope, step.name)
        elif isinstance(step, Emit):
            self._emit(scope, step.name)
        elif isinstance(step, Reserve):
            if self._skipped(fr, sid):
                return  # bindings already restored by journal replay
            bindings = yield ("reserve", step.claims)
            fr.ctx.update(bindings)
            binds = {
                k: (
                    ["part", v.id]
                    if isinstance(v, Part)
                    else ["slot", v.place, v.occupant.id if v.occupant else None]
                )
                for k, v in bindings.items()
            }
            locks = [c.lock for c in step.claims if isinstance(c, LockClaim)]
            self.journal.append(
                JEntry("reserve", name, sid, "", {"binds": binds, "locks": locks})
            )
        elif isinstance(step, Release):
            if self._skipped(fr, sid):
                return
            self._release(fr, step.names)
            self.journal.append(
                JEntry("release", name, sid, "", {"names": list(step.names)})
            )
        elif isinstance(step, Move):
            if self._skipped(fr, sid):
                return
            data = self._move_data(fr, step)
            self.journal.append(JEntry("intent", name, sid, "move", data))
            self._move(fr, step, path)
            self.journal.append(JEntry("done", name, sid, "move", data))
        elif isinstance(step, Rewrite):
            if self._skipped(fr, sid):
                return
            data = self._rewrite_data(fr, step)
            self.journal.append(JEntry("intent", name, sid, "rewrite", data))
            self._rewrite(fr, step, path)
            self.journal.append(JEntry("done", name, sid, "rewrite", data))
        else:
            raise TypeError(f"unknown step {step!r}")

    # -- journal data + replay --------------------------------------------

    def _move_data(self, fr: FlowRun, mv: Move) -> dict:
        part = fr.ctx.get(mv.part)
        lease = fr.ctx.get(mv.dst)
        try:
            src = self._resolve_place(fr, mv.src)
        except ClaimError:
            src = mv.src
        return {
            "part": getattr(part, "id", mv.part),
            "src": src,
            "dst_bind": mv.dst,
            "dst_place": lease.place if isinstance(lease, HeldSlot) else None,
        }

    def _rewrite_data(self, fr: FlowRun, rw: Rewrite) -> dict:
        part = fr.ctx.get(rw.consume)
        src = getattr(part, "place", None)
        outs = []
        for bind, ptype, dst in rw.outputs:
            if dst is None:
                outs.append([bind, ptype, src, None])
            else:
                lease = fr.ctx.get(dst)
                place = lease.place if isinstance(lease, HeldSlot) else None
                outs.append([bind, ptype, place, dst])
        return {"part": getattr(part, "id", rw.consume), "src": src, "outputs": outs}

    def _part_by_id(self, part_id: str) -> Part:
        return next(p for p in self.cell.parts if p.id == part_id)

    def _replay(self, entries: list[JEntry], runs: dict[str, FlowRun]):
        """Reconstruct marking + control state (locks, leases, bindings)
        from a journal. No availability checks: the journal only records
        operations that succeeded."""
        for e in entries:
            fr = runs[e.flow]
            if e.kind == "reserve":
                slot_binds = []
                for bind, val in e.data["binds"].items():
                    if val[0] == "part":
                        part = self._part_by_id(val[1])
                        part.claimed_by = fr
                        fr.ctx[bind] = part
                    else:
                        slot_binds.append((bind, val))
                for bind, val in slot_binds:  # after parts, for berth occupants
                    hs = HeldSlot(bind, val[1])
                    if len(val) > 2 and val[2] is not None:
                        hs.occupant = self._part_by_id(val[2])
                    fr.slots.append(hs)
                    fr.ctx[bind] = hs
                for lname in e.data["locks"]:
                    self._lock_holder[lname] = fr
                    fr.locks.add(lname)
                self._known_runs.add(fr)
            elif e.kind == "release":
                for rname in e.data["names"]:
                    if rname in fr.locks:
                        fr.locks.discard(rname)
                        self._lock_holder[rname] = None
                    else:
                        lease = fr.ctx.get(rname)
                        if isinstance(lease, HeldSlot):
                            lease.released = True
                            lease.occupant = None
            elif e.kind == "done" and e.op == "move":
                part = self._part_by_id(e.data["part"])
                self._vacate(fr, part)
                lease = fr.ctx.get(e.data["dst_bind"])
                if isinstance(lease, HeldSlot) and not lease.released:
                    lease.occupant = part
                part.place = e.data["dst_place"]
            elif e.kind == "done" and e.op == "rewrite":
                part = self._part_by_id(e.data["part"])
                src_lease = next(
                    (s for s in fr.slots if s.occupant is part), None
                )
                part.place = None
                part.claimed_by = None
                if src_lease is not None:
                    src_lease.occupant = None
                for bind, ptype, place, dst_bind in e.data["outputs"]:
                    new = Part(
                        id=f"{e.data['part']}.{bind}", type=ptype,
                        place=place, claimed_by=fr,
                    )
                    lease = src_lease if dst_bind is None else fr.ctx.get(dst_bind)
                    if isinstance(lease, HeldSlot) and not lease.released:
                        lease.occupant = new
                    self.cell.parts.append(new)
                    fr.ctx[bind] = new
            elif e.kind == "end":
                fr.done = True
                for lname in list(fr.locks):
                    self._lock_holder[lname] = None
                fr.locks.clear()
                for s in fr.slots:
                    s.released = True
                    s.occupant = None
                for p in self.cell.parts:
                    if p.claimed_by is fr:
                        p.claimed_by = None

    # -- events --------------------------------------------------------------

    def _emit(self, scope: Scope, name: str):
        scope.flags.add(name)
        for w in scope.waiters.pop(name, ()):
            self._event_blocked -= 1
            self._ready.append(w)

    # -- reservations ----------------------------------------------------------

    def _try_reserve(self, fr: FlowRun, claims: list):
        """Atomic: bind everything or nothing. Returns bindings dict or None."""
        picks: dict = {}
        tent_locks: list[str] = []
        tent_parts: list[Part] = []
        tent_slots: dict[str, int] = {}
        for c in claims:
            if isinstance(c, LockClaim):
                if self._lock_holder[c.lock] is not None or c.lock in tent_locks:
                    return None
                tent_locks.append(c.lock)
            elif isinstance(c, TokenClaim):
                part = next(
                    (
                        p
                        for p in self.cell.parts_at(c.place)
                        if p.type == c.part_type
                        and p.claimed_by is None
                        and p not in tent_parts
                    ),
                    None,
                )
                if part is None:
                    return None
                tent_parts.append(part)
                picks[c.bind] = part
                if c.with_berth:
                    # lease the spot the token stands in; occupied by the
                    # token itself, so no free capacity is consumed
                    picks[f"{c.bind}.berth"] = HeldSlot(
                        f"{c.bind}.berth", part.place, occupant=part
                    )
            elif isinstance(c, SlotClaim):
                if c.carrier:
                    carrier = picks.get(c.carrier) or fr.ctx.get(c.carrier)
                    if not isinstance(carrier, Part) or carrier.cap <= 0:
                        raise ClaimError(
                            f"slot claim '{c.bind}': '{c.carrier}' is not a "
                            f"claimed carrier part"
                        )
                    targets = (carrier.id,)
                else:
                    targets = c.places
                chosen = next(
                    (
                        pl
                        for pl in targets
                        if self.free_capacity(pl) - tent_slots.get(pl, 0) >= 1
                    ),
                    None,
                )
                if chosen is None:
                    return None
                tent_slots[chosen] = tent_slots.get(chosen, 0) + 1
                picks[c.bind] = HeldSlot(c.bind, chosen)
            else:
                raise TypeError(f"unknown claim {c!r}")
        # commit
        for name in tent_locks:
            self._lock_holder[name] = fr
            fr.locks.add(name)
            self.lock_log.append(LockEvent(self.now, name, "acquire", fr.flow.name))
        for part in tent_parts:
            part.claimed_by = fr
        for v in picks.values():
            if isinstance(v, HeldSlot):
                fr.slots.append(v)
        self._known_runs.add(fr)
        return picks

    def _release(self, fr: FlowRun, names: list[str]):
        for name in names:
            if name in fr.locks:
                self._lock_holder[name] = None
                fr.locks.discard(name)
                self.lock_log.append(
                    LockEvent(self.now, name, "release", fr.flow.name)
                )
                continue
            lease = fr.ctx.get(name)
            if isinstance(lease, HeldSlot) and not lease.released:
                lease.released = True
                lease.occupant = None  # occupant (if any) stays, now uncovered
                continue
            raise LockError(
                f"flow '{fr.flow.name}' releasing '{name}' which it does not hold"
            )
        self._retry_reserves()

    def _retry_reserves(self):
        progressed = True
        while progressed:
            progressed = False
            for entry in list(self._reserve_q):
                runner, claims = entry
                bindings = self._try_reserve(runner.fr, claims)
                if bindings is not None:
                    self._reserve_q.remove(entry)
                    runner.pending = bindings
                    self._ready.append(runner)
                    progressed = True

    def _wedge_report(self) -> str:
        lines = [f"wedged at t={self.now}:"]
        for runner, claims in self._reserve_q:
            lines.append(
                f"  flow '{runner.fr.flow.name}' blocked on reserve of "
                + ", ".join(self._describe_claim(c) for c in claims)
            )
        if self._event_blocked:
            lines.append(f"  {self._event_blocked} strand(s) awaiting events never emitted")
        return "\n".join(lines)

    @staticmethod
    def _describe_claim(c) -> str:
        if isinstance(c, LockClaim):
            return f"lock {c.lock}"
        if isinstance(c, TokenClaim):
            return f"{c.part_type}@{c.place}"
        if isinstance(c, SlotClaim):
            return f"slot in {'|'.join(c.places)}"
        return repr(c)

    # -- marking transitions -----------------------------------------------------

    def _resolve_place(self, fr: FlowRun, name: str) -> str:
        bound = fr.ctx.get(name)
        if isinstance(bound, HeldSlot):
            return bound.place
        if name in self.cell.places:
            return name
        raise ClaimError(f"'{name}' is neither a slot binding nor a place")

    def _dst_lease(self, fr: FlowRun, bind: str, path: str, what: str) -> HeldSlot:
        lease = fr.ctx.get(bind)
        if not isinstance(lease, HeldSlot) or lease.released or lease.occupant is not None:
            if isinstance(lease, HeldSlot):
                why = "released" if lease.released else f"occupied by {lease.occupant.id}"
            else:
                why = "no such claim"
            raise ClaimError(
                f"{path}: {what} -> '{bind}' has no empty held slot lease ({why}); "
                f"a part must never leave a place without a claimed destination"
            )
        return lease

    def _get_claimed_part(self, fr: FlowRun, bind: str, path: str) -> Part:
        part = fr.ctx.get(bind)
        if not isinstance(part, Part):
            raise ClaimError(f"{path}: '{bind}' is not a claimed part binding")
        if part.claimed_by is not fr:
            raise ClaimError(f"{path}: part {part.id} is not claimed by this flow")
        return part

    def _vacate(self, fr: FlowRun, part: Part):
        for s in fr.slots:
            if s.occupant is part:
                s.occupant = None

    def _move(self, fr: FlowRun, mv: Move, path: str):
        part = self._get_claimed_part(fr, mv.part, path)
        src = self._resolve_place(fr, mv.src)
        if part.place != src:
            raise ClaimError(
                f"{path}: part {part.id} is at {part.place}, not {src}"
            )
        lease = self._dst_lease(fr, mv.dst, path, f"move {part.id}")
        self._vacate(fr, part)
        lease.occupant = part
        part.place = lease.place
        self._retry_reserves()  # an uncovered source slot may unblock someone

    def _rewrite(self, fr: FlowRun, rw: Rewrite, path: str):
        part = self._get_claimed_part(fr, rw.consume, path)
        src = part.place
        src_lease = next((s for s in fr.slots if s.occupant is part), None)
        part.place = None  # consumed
        part.claimed_by = None
        if src_lease is not None:
            src_lease.occupant = None
        in_place_used = False
        for bind, ptype, dst in rw.outputs:
            if dst is None:
                if in_place_used:
                    raise ClaimError(
                        f"{path}: rewrite output {bind}: in-place slot of "
                        f"{part.id} already reused by an earlier output"
                    )
                in_place_used = True
                place, lease = src, src_lease
            else:
                lease = self._dst_lease(fr, dst, path, f"rewrite output {bind}")
                place = lease.place
            new = Part(id=f"{part.id}.{bind}", type=ptype, place=place, claimed_by=fr)
            if lease is not None:
                lease.occupant = new
            self.cell.parts.append(new)
            fr.ctx[bind] = new
        self._retry_reserves()
