"""M2: static claim checker + consequences report.

Walks a Flow symbolically (no execution) and verifies the DESIGN.md rules:

  rule 2  claim-before-leave, per segment: every Move/Rewrite destination
          must be a held, empty slot lease at that point in the program.
  rule 3  reserve-only-while-parked: a Reserve (a potential blocking point)
          is legal only when every live part sits in a parkable place.
  locks   every Prim's `needs` must be held where the prim runs.
  events  every awaited event must have an emitter in the same task scope
          (otherwise the await is a guaranteed wedge).

It also derives the consequences report: segments between reserve
boundaries with their claim coverage, the part-flow edges, and a
pipeline/shared classification of places measured in *claim scopes*
(a place claimed in >= 2 distinct Reserves of one flow is shared; a place
re-visited under one continuously-held lease stays a single stage).

Limitations (documented, revisited in M5): Par branches are walked
sequentially, so cross-branch move interleavings are not analyzed; event
ordering within one branch is not checked (runtime Wedged catches it).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .kernel import (
    AwaitEvent, Cell, Emit, Flow, LockClaim, Move, Par, Prim, Release,
    Reserve, Rewrite, Seq, SlotClaim, Task, TokenClaim,
)


@dataclass
class Violation:
    path: str
    msg: str

    def __str__(self):
        return f"{self.path}: {self.msg}"


@dataclass
class _Lease:
    bind: str
    places: tuple[str, ...]  # static names, or ("@carrier_bind",) for carriers
    occupant: str | None = None  # part binding
    released: bool = False
    carrier: str | None = None


@dataclass
class _SymPart:
    bind: str
    loc: object  # _Lease | tuple[str, ...]
    origin: str | None = None  # "token:type@place" for claimed tokens


@dataclass
class Segment:
    index: int
    origin: str
    acquired: list = field(default_factory=list)
    covered: list = field(default_factory=list)
    boundary: str = ""


@dataclass
class FlowReport:
    flow: str
    violations: list[Violation]
    segments: list[Segment]
    edges: list  # (src_places, dst_places, desc)
    scopes: dict  # place group tuple -> set of reserve scope ids claiming it
    wait_edges: list = field(default_factory=list)  # (held_node, wanted_node)

    @property
    def ok(self) -> bool:
        return not self.violations


@dataclass
class ProgramReport:
    """Whole-program verdict over a declared concurrent flow set: the
    per-flow reports plus cross-flow wait-cycle violations (rule 4)."""
    flow_reports: list[FlowReport]
    violations: list[Violation]

    @property
    def ok(self) -> bool:
        return not self.violations and all(r.ok for r in self.flow_reports)


def check(cell: Cell, flow: Flow) -> FlowReport:
    return _Checker(cell, flow).run()


def check_program(cell: Cell, flows: list[Flow]) -> ProgramReport:
    """Rule 4: no cross-flow wait cycles. Every reserve after a flow's
    first contributes held->wanted edges; a cycle in the union graph that
    spans >= 2 flow instances is a reachable schedule in which each flow
    waits on the other forever. Atomic acquisition (rule 1) cannot help
    between reserves — this pass closes that gap. Pass the flow multiset
    that may run concurrently (duplicates for clones of one flow)."""
    reports = [check(cell, f) for f in flows]
    tagged = []
    for i, (f, r) in enumerate(zip(flows, reports)):
        tag = f"{f.name}#{i}"
        tagged.extend((h, w, tag) for h, w in r.wait_edges)
    adj: dict[str, set] = {}
    for h, w, _ in tagged:
        adj.setdefault(h, set()).add(w)
        adj.setdefault(w, set())
    violations = []
    for comp in _sccs(adj):
        internal = [(h, w, t) for h, w, t in tagged if h in comp and w in comp]
        tags = sorted({t for _, _, t in internal})
        nontrivial = len(comp) > 1 or any(h == w for h, w, _ in internal)
        if internal and nontrivial and len(tags) >= 2:
            violations.append(Violation(
                "program",
                "cross-flow wait cycle among {" + ", ".join(sorted(comp)) + "} "
                f"between flows {tags}: a schedule exists where each holds "
                "part of what the other wants and both block forever — "
                "parked, but starving. Acquire these in one global order or "
                "merge the reserves.",
            ))
    return ProgramReport(reports, violations)


def _sccs(adj: dict[str, set]) -> list[set]:
    """Tarjan's strongly connected components."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    onstack: set = set()
    stack: list = []
    out: list[set] = []
    counter = [0]

    def strong(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        onstack.add(v)
        for w in adj.get(v, ()):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in onstack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = set()
            while True:
                w = stack.pop()
                onstack.discard(w)
                comp.add(w)
                if w == v:
                    break
            out.append(comp)

    for v in list(adj):
        if v not in index:
            strong(v)
    return out


def classify(reports: list[FlowReport]) -> dict[tuple, str]:
    """Role per place group. Shared = claimed in >=2 distinct reserve scopes
    of a single flow; otherwise source/sink/pipeline from part-flow edges."""
    ins: dict[tuple, set] = {}
    outs: dict[tuple, set] = {}
    max_scopes: dict[tuple, int] = {}
    for r in reports:
        for src, dst, _ in r.edges:
            outs.setdefault(src, set()).add(dst)
            ins.setdefault(dst, set()).add(src)
        for g, ids in r.scopes.items():
            max_scopes[g] = max(max_scopes.get(g, 0), len(ids))
    roles = {}
    for g in set(ins) | set(outs) | set(max_scopes):
        n = max_scopes.get(g, 0)
        i, o = ins.get(g, set()), outs.get(g, set())
        if n >= 2:
            roles[g] = f"SHARED — claimed in {n} scopes; deadlock analysis must watch it"
        elif i and not o:
            roles[g] = "sink"
        elif o and not i:
            roles[g] = "source"
        else:
            roles[g] = "pipeline (single claim scope: waiting here is backpressure)"
    return roles


def render(cell: Cell, reports: list[FlowReport]) -> str:
    lines = []
    for r in reports:
        lines.append(
            f"flow {r.flow}: "
            + ("OK" if r.ok else f"{len(r.violations)} violation(s)")
        )
        for v in r.violations:
            lines.append(f"  FAIL {v}")
        for s in r.segments:
            lines.append(f"  segment {s.index} [{s.origin}]")
            if s.acquired:
                lines.append("    acquires: " + ", ".join(s.acquired))
            for c in s.covered:
                lines.append(f"    {c}")
            lines.append(f"    boundary: {s.boundary}")
    lines.append("places:")
    for g, role in sorted(classify(reports).items()):
        lines.append(f"  {'|'.join(g)}: {role}")
    return "\n".join(lines)


class _Checker:
    def __init__(self, cell: Cell, flow: Flow):
        self.cell = cell
        self.flow = flow
        self.locks: set[str] = set()
        self.leases: dict[str, _Lease] = {}
        self.parts: dict[str, _SymPart] = {}
        self.violations: list[Violation] = []
        self.segments: list[Segment] = []
        self.edges: list = []
        self.scopes: dict[tuple, set] = {}
        self.scope_id = 0
        self.seg = Segment(1, "flow start")
        self.wait_edges: list[tuple[str, str]] = []

    def run(self) -> FlowReport:
        top = {"emits": set(), "awaits": set()}
        self._walk(Seq(self.flow.steps), self.flow.name, top)
        self._scope_close(top, self.flow.name)
        self._close_segment("flow end")
        return FlowReport(
            self.flow.name, self.violations, self.segments, self.edges,
            self.scopes, self.wait_edges,
        )

    # -- helpers ---------------------------------------------------------

    def _v(self, path: str, msg: str):
        self.violations.append(Violation(path, msg))

    @staticmethod
    def _fmt(places) -> str:
        return "|".join(places)

    def _places_of(self, part: _SymPart) -> tuple[str, ...]:
        return part.loc.places if isinstance(part.loc, _Lease) else part.loc

    def _resolve_places(self, name: str, path: str):
        if name in self.leases:
            return self.leases[name].places
        if name in self.cell.places:
            return (name,)
        self._v(path, f"'{name}' is neither a slot binding nor a place")
        return None

    def _parkable(self, places) -> bool:
        """Transitive: a part inside a carrier is parked iff the carrier's
        own current location is parkable (vice at torque: yes; vice riding
        the fork: no)."""
        for p in places:
            if p.startswith("@"):
                inner = self.parts.get(p[1:])
                if inner is None or not self._parkable(self._places_of(inner)):
                    return False
            elif not self.cell.places[p].parkable:
                return False
        return True

    def _close_segment(self, why: str):
        if self.parts:
            descs = []
            for b, part in self.parts.items():
                pls = self._places_of(part)
                mark = "" if self._parkable(pls) else " (NOT parkable)"
                descs.append(f"{b}@{self._fmt(pls)}{mark}")
            self.seg.boundary = f"{why}; parts: " + ", ".join(descs)
        else:
            self.seg.boundary = f"{why}; no parts held"
        self.segments.append(self.seg)

    def _scope_close(self, scope: dict, path: str):
        for name in sorted(scope["awaits"] - scope["emits"]):
            self._v(
                path,
                f"await '{name}' has no emitter in this task — guaranteed wedge",
            )

    # -- the walk -----------------------------------------------------------

    def _walk(self, step, path: str, scope: dict):
        if isinstance(step, Seq):
            for s in step.steps:
                self._walk(s, path, scope)
        elif isinstance(step, Task):
            sub = {"emits": set(), "awaits": set()}
            self._walk(Seq(step.body), f"{path}/{step.name}", sub)
            self._scope_close(sub, f"{path}/{step.name}")
        elif isinstance(step, Par):
            for i, b in enumerate(step.branches):
                self._walk(b, f"{path}/par{i}", scope)
        elif isinstance(step, Prim):
            for lk in step.needs:
                if lk not in self.locks:
                    self._v(
                        f"{path}/{step.label}",
                        f"needs lock '{lk}' which is not held here",
                    )
            if step.emits:
                scope["emits"].add(step.emits)
        elif isinstance(step, Emit):
            scope["emits"].add(step.name)
        elif isinstance(step, AwaitEvent):
            scope["awaits"].add(step.name)
        elif isinstance(step, Reserve):
            self._reserve(step, path)
        elif isinstance(step, Release):
            self._release(step, path)
        elif isinstance(step, Move):
            self._move(step, path)
        elif isinstance(step, Rewrite):
            self._rewrite(step, path)
        else:
            self._v(path, f"unknown step {step!r}")

    def _lease_node(self, lease: _Lease) -> str:
        if lease.carrier:
            carrier = self.parts.get(lease.carrier)
            inner = carrier.origin if carrier and carrier.origin else lease.carrier
            return f"slot:in({inner})"
        return "slot:" + "|".join(lease.places)

    def _reserve(self, step: Reserve, path: str):
        # rule 3: blocking is only safe while everything is parked
        for b, part in self.parts.items():
            pls = self._places_of(part)
            if not self._parkable(pls):
                self._v(
                    path,
                    f"reserve while part '{b}' is in non-parkable "
                    f"{self._fmt(pls)} — blocking here can wedge the cell",
                )
        # rule 4 bookkeeping: what this flow still holds while it blocks here
        held = {f"lock:{l}" for l in self.locks}
        held |= {
            self._lease_node(l) for l in self.leases.values() if not l.released
        }
        held |= {p.origin for p in self.parts.values() if p.origin}
        wanted: list[str] = []
        self.scope_id += 1
        if self.seg.acquired or self.seg.covered:  # don't emit an empty segment
            self._close_segment("reserve boundary")
            self.seg = Segment(len(self.segments) + 1, f"reserve #{self.scope_id}")
        else:
            self.seg.origin = f"reserve #{self.scope_id}"
        for c in step.claims:
            if isinstance(c, LockClaim):
                if c.lock not in self.cell.locks:
                    self._v(path, f"unknown lock '{c.lock}'")
                elif c.lock in self.locks:
                    self._v(path, f"reserve of lock '{c.lock}' already held")
                else:
                    self.locks.add(c.lock)
                    wanted.append(f"lock:{c.lock}")
                    self.seg.acquired.append(f"lock {c.lock}")
            elif isinstance(c, TokenClaim):
                if c.place not in self.cell.places:
                    self._v(path, f"unknown place '{c.place}'")
                elif c.bind in self.parts:
                    self._v(path, f"part binding '{c.bind}' already in use")
                else:
                    sym = _SymPart(
                        c.bind, (c.place,),
                        origin=f"token:{c.part_type}@{c.place}",
                    )
                    wanted.append(sym.origin)
                    self.parts[c.bind] = sym
                    desc = f"{c.bind}: {c.part_type}@{c.place}"
                    if c.with_berth:
                        berth = _Lease(
                            f"{c.bind}.berth", (c.place,), occupant=c.bind
                        )
                        self.leases[f"{c.bind}.berth"] = berth
                        sym.loc = berth
                        self.scopes.setdefault((c.place,), set()).add(
                            self.scope_id
                        )
                        desc += " (+berth)"
                    self.seg.acquired.append(desc)
            elif isinstance(c, SlotClaim):
                if c.carrier is not None and c.carrier not in self.parts:
                    self._v(
                        path,
                        f"slot claim '{c.bind}' on unknown carrier '{c.carrier}'",
                    )
                    continue
                if c.carrier is not None:
                    group = ("@" + c.carrier,)
                else:
                    unknown = [p for p in c.places if p not in self.cell.places]
                    if unknown:
                        self._v(
                            path,
                            f"unknown place(s) {unknown} in slot claim '{c.bind}'",
                        )
                        continue
                    group = tuple(c.places)
                if c.bind in self.leases and not self.leases[c.bind].released:
                    self._v(path, f"slot binding '{c.bind}' already held")
                else:
                    lease = _Lease(c.bind, group, carrier=c.carrier)
                    self.leases[c.bind] = lease
                    self.scopes.setdefault(group, set()).add(self.scope_id)
                    wanted.append(self._lease_node(lease))
                    self.seg.acquired.append(f"{c.bind}: slot in {self._fmt(group)}")
            else:
                self._v(path, f"unknown claim {c!r}")
        if held and wanted:
            self.wait_edges.extend((h, w) for h in held for w in sorted(set(wanted)))

    def _release(self, step: Release, path: str):
        for name in step.names:
            if name in self.locks:
                self.locks.discard(name)
                self.seg.covered.append(f"release lock {name}")
            elif name in self.leases and not self.leases[name].released:
                lease = self.leases[name]
                lease.released = True
                if lease.occupant is not None:
                    # occupant stays put, now uncovered: pin concrete places
                    self.parts[lease.occupant].loc = lease.places
                    lease.occupant = None
                self.seg.covered.append(f"release slot lease {name}")
            else:
                self._v(path, f"release of '{name}' which is not held")

    def _dst_lease(self, bind: str, path: str, what: str):
        lease = self.leases.get(bind)
        if lease is None or lease.released or lease.occupant is not None:
            if lease is None:
                why = "no such claim"
            elif lease.released:
                why = "lease was released"
            else:
                why = f"occupied by '{lease.occupant}'"
            self._v(
                path,
                f"{what} -> '{bind}' has no empty held slot lease ({why}) — "
                f"a part must never leave a place without a claimed destination",
            )
            return None
        return lease

    def _move(self, step: Move, path: str):
        part = self.parts.get(step.part)
        if part is None:
            self._v(path, f"move of unknown part binding '{step.part}'")
            return
        src = self._resolve_places(step.src, path)
        if src is None:
            return
        if self._places_of(part) != src:
            self._v(
                path,
                f"part '{step.part}' is at {self._fmt(self._places_of(part))}, "
                f"not {self._fmt(src)}",
            )
            return
        lease = self._dst_lease(step.dst, path, f"move {step.part}")
        if lease is None:
            return
        if isinstance(part.loc, _Lease):
            part.loc.occupant = None
        lease.occupant = step.part
        part.loc = lease
        self.edges.append((src, lease.places, f"move {step.part}"))
        self.seg.covered.append(
            f"move {step.part}: {self._fmt(src)} -> {self._fmt(lease.places)}"
            f"  (claim '{step.dst}')"
        )

    def _rewrite(self, step: Rewrite, path: str):
        part = self.parts.get(step.consume)
        if part is None:
            self._v(path, f"rewrite of unknown part binding '{step.consume}'")
            return
        src = self._places_of(part)
        src_lease = part.loc if isinstance(part.loc, _Lease) else None
        del self.parts[step.consume]
        if src_lease is not None:
            src_lease.occupant = None
        in_place_used = False
        for bind, _ptype, dst in step.outputs:
            if dst is None:
                if in_place_used:
                    self._v(path, f"rewrite output '{bind}': in-place slot already reused")
                    continue
                in_place_used = True
                loc = src_lease if src_lease is not None else src
                if src_lease is not None:
                    src_lease.occupant = bind
                self.seg.covered.append(
                    f"rewrite {step.consume} -> {bind}  (in place @ {self._fmt(src)})"
                )
            else:
                lease = self._dst_lease(dst, path, f"rewrite output '{bind}'")
                if lease is None:
                    continue
                lease.occupant = bind
                loc = lease
                self.edges.append((src, lease.places, f"rewrite {bind}"))
                self.seg.covered.append(
                    f"rewrite {step.consume} -> {bind}: {self._fmt(src)} -> "
                    f"{self._fmt(lease.places)}  (claim '{dst}')"
                )
            self.parts[bind] = _SymPart(bind, loc)
