"""M5: soundness oracle — exhaustive interleaving explorer.

The timed simulator executes ONE schedule. The explorer executes ALL of
them: an untimed small-step semantics where any runnable strand may fire
next, memoized over canonical states. Untimed interleavings are a superset
of every timed schedule, so a property proven here holds for any choice of
durations. The semantics are re-implemented independently of sim.py on
purpose: an oracle sharing the implementation under test can't catch its
bugs.

Terminal states classify as:
  completed — all flows finished
  stalled   — global deadlock, but every part is in a parkable location
              (transitively through carriers): physically safe starvation
  wedged    — global deadlock with a part somewhere non-parkable: the
              physical failure the claim rules must make unreachable
  violation — a ClaimError/LockError fired en route (program bug)

Oracle property (tests): programs the static checker accepts have zero
reachable `wedged` and zero `violation` states, and all `completed`
terminals agree on the final marking (confluence). `stalled` measures the
documented gap: cross-flow lock cycles that rule 3's per-flow analysis
does not see (DESIGN.md's optional whole-program lock ordering).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .kernel import (
    AwaitEvent, Cell, Emit, Flow, LockClaim, Move, Par, Prim, Release,
    Reserve, Rewrite, Seq, SlotClaim, Task, TokenClaim,
)
from .sim import ClaimError, LockError


# --- program compilation: step tree -> atoms + prerequisite sets -----------

@dataclass(frozen=True)
class Atom:
    aid: int
    step: object
    scope: int  # event namespace (one per Task instance)
    label: str


class Program:
    def __init__(self, flow: Flow):
        self.name = flow.name
        self.atoms: list[Atom] = []
        self.prereqs: dict[int, frozenset] = {}
        self._scopes = 0
        self._walk(Seq(flow.steps), frozenset(), 0, flow.name)
        self.n = len(self.atoms)

    def _walk(self, node, deps: frozenset, scope: int, path: str) -> frozenset:
        if isinstance(node, Seq):
            for child in node.steps:
                deps = self._walk(child, deps, scope, path)
            return deps
        if isinstance(node, Task):
            self._scopes += 1
            return self._walk(
                Seq(node.body), deps, self._scopes, f"{path}/{node.name}"
            )
        if isinstance(node, Par):
            exits = frozenset()
            for i, b in enumerate(node.branches):
                exits |= self._walk(b, deps, scope, f"{path}/par{i}")
            return exits  # join: successors need every branch tail
        if isinstance(node, Prim):
            label = f"{path}/{node.label}"
        elif isinstance(node, Move):
            label = f"{path}/move:{node.part}"
        elif isinstance(node, Rewrite):
            label = f"{path}/rewrite:{node.consume}"
        else:
            label = f"{path}/{type(node).__name__}"
        aid = len(self.atoms)
        self.atoms.append(Atom(aid, node, scope, label))
        self.prereqs[aid] = deps
        return frozenset([aid])


# --- world state -------------------------------------------------------------

class _W:
    __slots__ = ("parts", "locks", "leases", "binds", "events", "completed")

    def __init__(self, parts, locks, leases, binds, events, completed):
        self.parts = parts        # id -> [type, place|None, claimed_by|None]
        self.locks = locks        # name -> flow|None
        self.leases = leases      # (flow, bind) -> [place, occupant_id|None]
        self.binds = binds        # (flow, bind) -> part id
        self.events = events      # {(flow, scope, name)}
        self.completed = completed  # [set(aid)] per program


@dataclass
class ExploreResult:
    counts: Counter
    witnesses: dict          # class -> transition trace to one example
    markings: set            # distinct (type, place) multisets at completion
    states: int = 0

    def __getitem__(self, k):
        return self.counts[k]


class Explorer:
    def __init__(self, cell: Cell, flows: list[Flow]):
        assert len({f.name for f in flows}) == len(flows)
        self.programs = [Program(f) for f in flows]
        self.places = cell.places
        self.carrier_caps = {p.id: p.cap for p in cell.parts if p.cap > 0}
        self._init = self.pack(_W(
            {p.id: [p.type, p.place, None] for p in cell.parts},
            {n: None for n in cell.locks},
            {}, {}, set(),
            [set() for _ in self.programs],
        ))

    # -- canonical encoding ---------------------------------------------------

    @staticmethod
    def pack(w: _W) -> tuple:
        return (
            tuple(sorted((i, t, p or "", c or "") for i, (t, p, c) in w.parts.items())),
            tuple(sorted((n, h or "") for n, h in w.locks.items())),
            tuple(sorted((f, b, pl, occ or "") for (f, b), (pl, occ) in w.leases.items())),
            tuple(sorted((f, b, pid) for (f, b), pid in w.binds.items())),
            tuple(sorted(w.events)),
            tuple(frozenset(c) for c in w.completed),
        )

    def unpack(self, s: tuple) -> _W:
        return _W(
            {i: [t, p or None, c or None] for i, t, p, c in s[0]},
            {n: h or None for n, h in s[1]},
            {(f, b): [pl, occ or None] for f, b, pl, occ in s[2]},
            {(f, b): pid for f, b, pid in s[3]},
            set(s[4]),
            [set(c) for c in s[5]],
        )

    # -- capacity / parkability ------------------------------------------------

    def _cap(self, target: str) -> int:
        if target in self.places:
            return self.places[target].cap
        if target in self.carrier_caps:
            return self.carrier_caps[target]
        raise ClaimError(f"unknown place or carrier '{target}'")

    def _free(self, w: _W, target: str) -> int:
        active = [l for l in w.leases.values() if l[0] == target]
        covered = {l[1] for l in active if l[1]}
        uncovered = sum(
            1 for pid, p in w.parts.items()
            if p[1] == target and pid not in covered
        )
        return self._cap(target) - uncovered - len(active)

    def _parkable(self, target: str, w: _W) -> bool:
        if target in self.places:
            return self.places[target].parkable
        carrier = w.parts.get(target)
        if carrier is None or carrier[1] is None:
            return False
        return self._parkable(carrier[1], w)

    # -- reservation --------------------------------------------------------------

    def _reserve(self, flow: str, claims, w: _W, commit: bool) -> bool:
        lock_picks: list[str] = []
        part_picks: dict[str, str] = {}
        slot_picks: dict[str, tuple] = {}  # bind -> (place, occupant|None)
        tent: Counter = Counter()
        for c in claims:
            if isinstance(c, LockClaim):
                if w.locks.get(c.lock) is not None or c.lock in lock_picks:
                    return False
                lock_picks.append(c.lock)
            elif isinstance(c, TokenClaim):
                pid = next(
                    (
                        i for i, (t, pl, cl) in sorted(w.parts.items())
                        if t == c.part_type and pl == c.place and cl is None
                        and i not in part_picks.values()
                    ),
                    None,
                )
                if pid is None:
                    return False
                part_picks[c.bind] = pid
                if c.with_berth:
                    slot_picks[f"{c.bind}.berth"] = (w.parts[pid][1], pid)
            elif isinstance(c, SlotClaim):
                if c.carrier:
                    cpid = part_picks.get(c.carrier) or w.binds.get((flow, c.carrier))
                    if cpid is None or cpid not in self.carrier_caps:
                        raise ClaimError(
                            f"slot claim '{c.bind}': '{c.carrier}' is not a "
                            f"claimed carrier"
                        )
                    targets = (cpid,)
                else:
                    targets = c.places
                chosen = next(
                    (t for t in targets if self._free(w, t) - tent[t] >= 1), None
                )
                if chosen is None:
                    return False
                tent[chosen] += 1
                slot_picks[c.bind] = (chosen, None)
            else:
                raise ClaimError(f"unknown claim {c!r}")
        if commit:
            for n in lock_picks:
                w.locks[n] = flow
            for b, pid in part_picks.items():
                w.parts[pid][2] = flow
                w.binds[(flow, b)] = pid
            for b, (pl, occ) in slot_picks.items():
                w.leases[(flow, b)] = [pl, occ]
        return True

    # -- transition firing -----------------------------------------------------

    def enabled(self, w: _W):
        out = []
        for idx, prog in enumerate(self.programs):
            comp = w.completed[idx]
            if len(comp) == prog.n:
                continue
            for atom in prog.atoms:
                if atom.aid in comp or not self.programs[idx].prereqs[atom.aid] <= comp:
                    continue
                st = atom.step
                if isinstance(st, AwaitEvent):
                    if (prog.name, atom.scope, st.name) not in w.events:
                        continue
                elif isinstance(st, Reserve):
                    if not self._reserve(prog.name, st.claims, w, commit=False):
                        continue
                out.append((idx, atom))
        return out

    def fire(self, w: _W, idx: int, atom: Atom):
        prog = self.programs[idx]
        flow = prog.name
        st = atom.step
        if isinstance(st, Prim):
            for lk in st.needs:
                if w.locks.get(lk) != flow:
                    raise LockError(f"{atom.label}: needs lock '{lk}' not held")
            if st.emits:
                w.events.add((flow, atom.scope, st.emits))
        elif isinstance(st, Emit):
            w.events.add((flow, atom.scope, st.name))
        elif isinstance(st, AwaitEvent):
            pass  # guard checked in enabled()
        elif isinstance(st, Reserve):
            self._reserve(flow, st.claims, w, commit=True)
        elif isinstance(st, Release):
            for n in st.names:
                if w.locks.get(n) == flow:
                    w.locks[n] = None
                elif (flow, n) in w.leases:
                    del w.leases[(flow, n)]  # occupant stays, now uncovered
                else:
                    raise ClaimError(f"release of '{n}' which is not held")
        elif isinstance(st, Move):
            self._move(flow, st, w, atom.label)
        elif isinstance(st, Rewrite):
            self._rewrite(flow, st, w, atom.label)
        else:
            raise ClaimError(f"unknown step {st!r}")
        comp = w.completed[idx]
        comp.add(atom.aid)
        if len(comp) == prog.n:  # end of flow: release everything
            for n, h in w.locks.items():
                if h == flow:
                    w.locks[n] = None
            for k in [k for k in w.leases if k[0] == flow]:
                del w.leases[k]
            for k in [k for k in w.binds if k[0] == flow]:
                del w.binds[k]
            for p in w.parts.values():
                if p[2] == flow:
                    p[2] = None

    def _move(self, flow: str, st: Move, w: _W, label: str):
        pid = w.binds.get((flow, st.part))
        if pid is None or w.parts[pid][2] != flow:
            raise ClaimError(f"{label}: '{st.part}' is not a claimed part")
        if (flow, st.src) in w.leases:
            src = w.leases[(flow, st.src)][0]
        elif st.src in self.places or st.src in self.carrier_caps:
            src = st.src
        else:
            raise ClaimError(f"{label}: unknown source '{st.src}'")
        if w.parts[pid][1] != src:
            raise ClaimError(f"{label}: part at {w.parts[pid][1]}, not {src}")
        dst = w.leases.get((flow, st.dst))
        if dst is None or dst[1] is not None:
            raise ClaimError(
                f"{label}: no empty held slot lease '{st.dst}' — a part must "
                f"never leave a place without a claimed destination"
            )
        for k, l in w.leases.items():
            if k[0] == flow and l[1] == pid:
                l[1] = None
        dst[1] = pid
        w.parts[pid][1] = dst[0]

    def _rewrite(self, flow: str, st: Rewrite, w: _W, label: str):
        pid = w.binds.get((flow, st.consume))
        if pid is None or w.parts[pid][2] != flow:
            raise ClaimError(f"{label}: '{st.consume}' is not a claimed part")
        src = w.parts[pid][1]
        src_lease = next(
            (l for k, l in w.leases.items() if k[0] == flow and l[1] == pid),
            None,
        )
        w.parts[pid][1] = None
        w.parts[pid][2] = None
        if src_lease is not None:
            src_lease[1] = None
        in_place = False
        for bind, ptype, dstb in st.outputs:
            if dstb is None:
                if in_place:
                    raise ClaimError(f"{label}: in-place slot already reused")
                in_place = True
                place, lease = src, src_lease
            else:
                lease = w.leases.get((flow, dstb))
                if lease is None or lease[1] is not None:
                    raise ClaimError(
                        f"{label}: output '{bind}' has no empty held slot lease"
                    )
                place = lease[0]
            nid = f"{pid}.{bind}"
            w.parts[nid] = [ptype, place, flow]
            if lease is not None:
                lease[1] = nid
            w.binds[(flow, bind)] = nid

    # -- classification ------------------------------------------------------------

    def classify(self, w: _W) -> str:
        if all(len(c) == p.n for c, p in zip(w.completed, self.programs)):
            return "completed"
        for pid, (t, pl, cl) in w.parts.items():
            if pl is not None and not self._parkable(pl, w):
                return "wedged"
        return "stalled"

    @staticmethod
    def marking(w: _W) -> tuple:
        return tuple(sorted(
            (t, pl) for t, pl, _ in w.parts.values() if pl is not None
        ))


def explore(cell: Cell, flows: list[Flow], max_states: int = 500_000) -> ExploreResult:
    ex = Explorer(cell, flows)
    init = ex._init
    visited = {init}
    parents: dict = {init: None}
    stack = [init]
    res = ExploreResult(Counter(), {}, set())

    def trace(s):
        out = []
        while parents.get(s):
            s, label = parents[s]
            out.append(label)
        return list(reversed(out))

    while stack:
        s = stack.pop()
        w = ex.unpack(s)
        en = ex.enabled(w)
        if not en:
            cls = ex.classify(w)
            res.counts[cls] += 1
            res.witnesses.setdefault(cls, trace(s))
            if cls == "completed":
                res.markings.add(ex.marking(w))
            continue
        for idx, atom in en:
            w2 = ex.unpack(s)
            try:
                ex.fire(w2, idx, atom)
            except (ClaimError, LockError) as err:
                res.counts["violation"] += 1
                res.witnesses.setdefault(
                    "violation", trace(s) + [f"{ex.programs[idx].name}: {err}"]
                )
                continue
            ns = ex.pack(w2)
            if ns not in visited:
                if len(visited) >= max_states:
                    raise RuntimeError(f"state space exceeds {max_states}")
                visited.add(ns)
                parents[ns] = (s, f"{ex.programs[idx].name}:{atom.label}")
                stack.append(ns)
    res.states = len(visited)
    return res
