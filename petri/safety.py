"""Safe states — deadlock avoidance without planning to the end. Prototype.

A controller that only ever looks one move ahead cannot see a dead end
coming: two raw parts picked while V1 still holds a semi, and nothing can
move again. It does not need to plan to completion to avoid that. It needs
to know, of the state a move leads to, whether the cell can still keep
producing from there — and refuse the move if not.

That question has an exact answer, because the state space of a continual
cell is finite once four things are forgotten:

  * part identity — a part is its kind, `state` and nesting; its label and
    id are dropped. Resources keep theirs: V1 is not V2.
  * supply — the source is modelled as never running dry.
  * delivered parts — sinks (places no transition consumes from) are gone.
  * time — every transition fires atomically.

The cell's states and firings then form a finite graph. A state is **safe**
if it can reach a cycle that delivers a part — a strongly connected
component with an edge inside it that deposits into a sink. From a safe
state the cell can produce forever; from any other it cannot, however well
it is steered. Refusing exactly the moves into unsafe states is the most
permissive rule there is: it forbids nothing that could still work.

At runtime a move is checked against the marking it will lead to once every
running instance has completed (`PetriEngine.pending_outputs`). Completion
only adds tokens, so the order instances finish in does not matter. A move
that is only enabled because a running instance has not finished yet is
refused — the controller waits for the completion instead.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Dict, Hashable, List, Sequence, Set, Tuple

from .engine import PetriEngine
from .net import PetriNet, Phase
from .scenarios import load_scenario
from .scheduler import EnabledEntry
from .tokens import ResourceToken, Token

Marking = Dict[str, List[Token]]
Key = Tuple[Hashable, ...]


def _shape(tok: Token) -> Hashable:
    """A token with its identity forgotten, unless it is a resource."""
    if isinstance(tok, ResourceToken):
        return ("R", tok.resource_type, tok.resource_id)
    return (
        "T", tok.kind,
        tuple(sorted((k, repr(v)) for k, v in tok.data.items() if k != "label")),
        tuple(sorted((role, _shape(p)) for role, p in tok.parts.items())),
    )


class SafeSet:
    """The safe states of a scenario, computed once by exhaustive search."""

    def __init__(self, path: Path, *, source: str = "source") -> None:
        net = load_scenario(path)
        # Every transition completes the moment it fires: time is forgotten.
        self._net: PetriNet = replace(net, transitions={
            tid: replace(t, static_phases=(Phase("atomic", 0),))
            for tid, t in net.transitions.items()
        })
        if any(arc.min_age for t in net.transitions.values() for arc in t.consume):
            raise ValueError("min_age guards depend on token age, which this model forgets")
        consumed = {arc.place for t in net.transitions.values() for arc in t.consume}
        for merge in net.merges.values():
            if merge.id in consumed:
                consumed.update(merge.inputs)
        self.sinks = frozenset(net.places) - consumed
        self._source = source
        if not net.places[source].tokens:
            raise ValueError(f"source {source!r} has no token to model supply with")
        self._raw = net.places[source].tokens[0]

        start = {pid: list(p.tokens) for pid, p in net.places.items()}
        self.start = self.key(start)
        self.graph, self._delivering = self._explore(start)
        self.safe = self._can_reach_a_delivering_cycle()

    # ------------------------------------------------------------------ #
    # The abstract state                                                  #
    # ------------------------------------------------------------------ #
    def key(self, marking: Marking) -> Key:
        """The marking with part identity, supply and delivered parts forgotten."""
        return tuple(sorted(
            (pid, tuple(sorted(_shape(t) for t in toks)))
            for pid, toks in marking.items()
            if pid not in self.sinks and pid != self._source
        ))

    def _load(self, marking: Marking) -> PetriEngine:
        """Put *marking* into the scratch net; return an engine over it with
        the `@goal` gates lifted — the model is the physical envelope."""
        for pid, place in self._net.places.items():
            for tok in list(place.tokens):
                place.remove(tok)
            if pid not in self.sinks:
                for tok in marking.get(pid, ()):
                    place.add(tok)
        engine = PetriEngine(self._net)
        engine.set_goal_override(True)
        return engine

    def _marking(self) -> Marking:
        return {pid: list(p.tokens) for pid, p in self._net.places.items()}

    # ------------------------------------------------------------------ #
    # Exploration                                                         #
    # ------------------------------------------------------------------ #
    def _successors(self, marking: Marking) -> List[Tuple[Marking, bool]]:
        """Every marking one atomic firing leads to, and whether it delivered."""
        # Supply never runs dry: one fresh raw part, the same for every
        # firing tried from this state so token ids stay stable across reloads.
        marking = {**marking, self._source: [Token(kind=self._raw.kind, data=self._raw.data)]}
        choices = [(t.id, [tok.id for tok in consumed])
                   for t, bindings in self._load(marking).enabled_transitions()
                   for consumed, _ in bindings]
        out = []
        for tid, token_ids in choices:
            self._load(marking).fire(tid, token_ids)
            after = self._marking()
            out.append((after, any(after[s] for s in self.sinks)))
        return out

    def _explore(self, start: Marking) -> Tuple[Dict[Key, Set[Key]], Set[Tuple[Key, Key]]]:
        graph: Dict[Key, Set[Key]] = {}
        delivering: Set[Tuple[Key, Key]] = set()
        example = {self.key(start): start}
        frontier = [self.key(start)]
        while frontier:
            k = frontier.pop()
            if k in graph:
                continue
            graph[k] = set()
            for after, delivered in self._successors(example[k]):
                k2 = self.key(after)
                graph[k].add(k2)
                if delivered:
                    delivering.add((k, k2))
                if k2 not in example:
                    example[k2] = after
                    frontier.append(k2)
        return graph, delivering

    def _can_reach_a_delivering_cycle(self) -> Set[Key]:
        component = _strongly_connected(self.graph)
        productive = {component[a] for a, b in self._delivering
                      if component[a] == component[b]}
        safe = {k for k in self.graph if component[k] in productive}
        preds: Dict[Key, List[Key]] = {k: [] for k in self.graph}
        for a, succs in self.graph.items():
            for b in succs:
                preds[b].append(a)
        frontier = list(safe)
        while frontier:
            for p in preds[frontier.pop()]:
                if p not in safe:
                    safe.add(p)
                    frontier.append(p)
        return safe

    # ------------------------------------------------------------------ #
    # Runtime                                                             #
    # ------------------------------------------------------------------ #
    def _projected(self, engine: PetriEngine) -> Marking:
        """The live marking once every running instance has completed."""
        marking = {pid: list(p.tokens) for pid, p in engine.net.places.items()}
        for pid, tok in engine.pending_outputs():
            marking[pid].append(tok)
        return marking

    def is_safe(self, engine: PetriEngine) -> bool:
        return self.key(self._projected(engine)) in self.safe

    def allows(self, engine: PetriEngine, transition_id: str,
               token_ids: Sequence[str]) -> bool:
        """True if firing this binding leaves the cell able to keep producing."""
        marking = self._projected(engine)
        # Supply is not part of the state: load only what this firing takes.
        source = marking[self._source]
        marking[self._source] = [t for t in source if t.id in token_ids] or source[:1]
        scratch = self._load(marking)
        try:
            scratch.fire(transition_id, list(token_ids))
        except RuntimeError:
            return False  # enabled only until a running instance lands: wait
        return self.key(self._marking()) in self.safe

    def filter(self, engine: PetriEngine,
               enabled: List[EnabledEntry]) -> List[EnabledEntry]:
        """The enabled set with every binding into an unsafe state removed.

        Bindings that differ only in which interchangeable part they take
        lead to the same state, so each shape of binding is judged once."""
        verdict: Dict[Hashable, bool] = {}
        out = []
        for t, bindings in enabled:
            kept = []
            for consumed, b in bindings:
                shape = (t.id, tuple(_shape(tok) for tok in consumed))
                if shape not in verdict:
                    verdict[shape] = self.allows(engine, t.id, [tok.id for tok in consumed])
                if verdict[shape]:
                    kept.append((consumed, b))
            if kept:
                out.append((t, kept))
        return out


def _strongly_connected(graph: Dict[Key, Set[Key]]) -> Dict[Key, int]:
    """Tarjan's algorithm, iterative: node -> component number."""
    index: Dict[Key, int] = {}
    low: Dict[Key, int] = {}
    on_stack: Set[Key] = set()
    stack: List[Key] = []
    component: Dict[Key, int] = {}
    counter = 0
    components = 0
    for root in graph:
        if root in index:
            continue
        work = [(root, iter(graph[root]))]
        index[root] = low[root] = counter; counter += 1
        stack.append(root); on_stack.add(root)
        while work:
            node, succs = work[-1]
            for nxt in succs:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter; counter += 1
                    stack.append(nxt); on_stack.add(nxt)
                    work.append((nxt, iter(graph[nxt])))
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        component[member] = components
                        if member == node:
                            break
                    components += 1
    return component
