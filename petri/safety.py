"""Safe states — deadlock avoidance without planning to the end. Prototype.

A controller that only ever looks one move ahead cannot see a dead end
coming: two raw parts picked while V1 still holds a semi, and nothing can
move again. It does not need to plan to completion to avoid that. It needs
to know, of the state a move leads to, whether the cell can still keep
producing from there — and refuse the move if not.

`never` rules trim what the physics allows down to what is wanted: each is a
global predicate (the grammar of a goal rule's `when`) naming states the
cell must not enter. `never_fire` rules ban a move instead of a state —
`{clamp: "!in_chuck"}`: never clamp an empty chuck; the state the move
would have left stays reachable by every other move. `allow` says the same
the other way round — `{op1: "door_closed, chuck_closed"}`: op1 only when
shut and clamped — when that reads better; a move takes one or the other. Rules remove states; the safe set is then computed on
what remains, so a rule that strands the cell shows up as doomed states at
setup, not as a stuck cell on the floor.

`impossible` names states the net itself must never reach — the safety
invariants its interlocks are there to guarantee, such as the arm inside
a shut door. Nothing is removed: the load fails, with an example, if the
physics can reach one, so an edit that breaks an interlock cannot go
unnoticed behind a rule that quietly takes its place.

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

import argparse
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Dict, Hashable, List, Mapping, Optional, Sequence, Set, Tuple

import yaml

from .engine import PetriEngine
from .net import PetriNet, Phase
from .scenarios import list_scenarios, load_scenario
from .scheduler import EnabledEntry
from .tokens import ResourceToken, Token

Marking = Dict[str, List[Token]]
Key = Tuple[Hashable, ...]
Move = Tuple[str, Key]          # (transition id, the state it leads to)

# Workflows live apart from nets: a workflow names the net it trims, so no
# scenario file changes and nothing that runs a scenario ever reads one.
WORKFLOW_DIR = Path(__file__).parent / "workflows"
WORKFLOW_KEYS = {"net", "description", "never", "never_fire", "allow", "impossible",
                 "prefer", "durations", "deliver"}
# What a workflow may ask the pump to prefer among the moves it allows.
PREFERENCES = {
    "fewest_moves",    # the next delivery in the fewest moves
    "throughput",      # the most parts per tick, by the durations (petri.rhythm)
}


def _shape(tok: Token) -> Hashable:
    """A token with its identity forgotten, unless it is a resource."""
    if isinstance(tok, ResourceToken):
        return ("R", tok.resource_type, tok.resource_id)
    return (
        "T", tok.kind,
        tuple(sorted((k, repr(v)) for k, v in tok.data.items() if k != "label")),
        tuple(sorted((role, _shape(p)) for role, p in tok.parts.items())),
    )


def _describe(shape: Hashable) -> str:
    """A token shape in a few characters: V1[semi] is vise V1 holding a semi
    part, G2[done] gripper G2 holding a done one, a bare part what it
    carries — its state first, then any other attribute (op1/B: op1 done,
    face B to the chuck)."""
    if shape[0] == "R":
        return shape[2]
    _, kind, data, parts = shape
    if not parts:
        attrs = dict(data)
        values = [attrs.pop("state", None)] + [attrs[k] for k in sorted(attrs)]
        return "/".join(v.strip("'") for v in values if v) or kind
    held = [_describe(p) for _, p in parts if p[0] == "R"]
    inside = [_describe(p) for _, p in parts if p[0] != "R"]
    return "+".join(held) + (f"[{','.join(inside)}]" if inside else "")


class SafeSet:
    """The safe states of a scenario, computed once by exhaustive search."""

    def __init__(self, path: Path, *, source: str = "source",
                 never: Sequence[str] = (), prefer: Optional[str] = None,
                 durations: Optional[Mapping[str, int]] = None,
                 deliver: Optional[Sequence[str]] = None,
                 never_fire: Optional[Mapping[str, str]] = None,
                 allow: Optional[Mapping[str, str]] = None,
                 impossible: Sequence[str] = (),
                 max_states: int = 50_000) -> None:
        if prefer is not None and prefer not in PREFERENCES:
            raise ValueError(f"unknown preference {prefer!r} (known: {sorted(PREFERENCES)})")
        self.prefer = prefer
        if prefer == "throughput" and durations is None:
            raise ValueError("prefer: throughput needs durations to plan with")
        self.durations: Optional[Dict[str, int]] = None if durations is None else dict(durations)
        net = load_scenario(path)
        # How long each transition takes, in pump ticks — None when the
        # workflow declares no durations and nothing timed is asked of it.
        self.ticks: Optional[Dict[str, int]] = (
            None if durations is None else _transition_ticks(net, durations))
        self.path = path
        self.scenario = path.stem   # the scenario id this is the analysis of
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
        # The sinks a finished part lands in. Every sink by default; a cell
        # with a scrap bin names its output, or offcuts count as deliveries.
        unknown = sorted(set(deliver or ()) - self.sinks)
        if unknown:
            raise ValueError(f"deliver names places that are not sinks: {unknown} "
                             f"(sinks: {sorted(self.sinks)})")
        self.delivers = frozenset(deliver) if deliver else self.sinks
        # One scratch engine, cleared and refilled for every state tried: the
        # net never changes, so neither need its validated conditions.
        self._engine = PetriEngine(self._net, history=False)
        self._engine.set_goal_override(True)
        self.source = source        # the place modelled as never running dry
        if not net.places[source].tokens:
            raise ValueError(f"source {source!r} has no token to model supply with")
        self.raw = net.places[source].tokens[0]   # what supply hands out

        start = {pid: list(p.tokens) for pid, p in net.places.items()}
        self.start = self.key(start)
        self.never = list(never)
        # never_fire: transition -> the predicate under which it must not start;
        # allow: transition -> the predicate it may start only under.
        self.bans: Dict[str, str] = dict(never_fire or {})
        self.allows: Dict[str, str] = dict(allow or {})
        for key, rules in (("never_fire", self.bans), ("allow", self.allows)):
            unknown = sorted(set(rules) - set(net.transitions))
            if unknown:
                raise ValueError(f"{key} names unknown transitions: {unknown}")
        both = sorted(set(self.bans) & set(self.allows))
        if both:
            raise ValueError(f"never_fire and allow both name {both}: give a move one rule")
        # Each move rule as it reads: "never_fire clamp when ...".
        self.move_rules: Dict[str, str] = {
            **{tid: f"never_fire {tid} when {w}" for tid, w in self.bans.items()},
            **{tid: f"allow {tid} only when {w}" for tid, w in self.allows.items()}}
        # state -> {(transition, next state)}: every firing the physics allows.
        # _examples: one concrete marking per state, to test rules on and to
        # draw the state with.
        self._max_states = max_states
        self.moves, self._delivering, self._examples = self._explore(start)
        # Which rules each state breaks. A rule the start breaks is a
        # contradiction in the setup, not a state to avoid.
        self.broken: Dict[Key, List[str]] = {}
        for k, marking in self._examples.items():
            engine = self._load(marking)
            hit = [rule for rule in self.never if engine.holds(rule)]
            if hit:
                self.broken[k] = hit
        if self.start in self.broken:
            raise ValueError(f"the start state breaks {self.broken[self.start]}")
        self.impossible = list(impossible)
        for rule in self.impossible:
            reached = [k for k, marking in self._examples.items()
                       if self._load(marking).holds(rule)]
            if reached:
                raise ValueError(f"impossible {rule}: the net reaches it in "
                                 f"{len(reached)} states, e.g. "
                                 f"{self.describe(_simplest(reached))}")
        # Which of each state's moves a never_fire rule bans (checking every
        # state also validates every predicate, loudly, at load).
        self.banned: Dict[Key, Set[str]] = {}
        for k, marking in self._examples.items():
            hit = self.banned_in(marking) & {tid for tid, _ in self.moves[k]}
            if hit:
                self.banned[k] = hit
        self.physics_safe = _can_reach_a_delivering_cycle(
            {k: {b for _, b in ms} for k, ms in self.moves.items()}, self._delivering)
        allowed = {k: {b for tid, b in ms
                       if b not in self.broken and tid not in self.banned.get(k, ())}
                   for k, ms in self.moves.items() if k not in self.broken}
        self.safe = _can_reach_a_delivering_cycle(allowed, self._delivering)
        # Fewest moves from each safe state to its next delivery, never
        # leaving the safe set — what `fewest_moves` steers by.
        self.to_delivery = _moves_to_delivery(allowed, self.safe, self._delivering)

    # ------------------------------------------------------------------ #
    # The abstract state                                                  #
    # ------------------------------------------------------------------ #
    def key(self, marking: Marking) -> Key:
        """The marking with part identity, supply and delivered parts forgotten."""
        return tuple(sorted(
            (pid, tuple(sorted(_shape(t) for t in toks)))
            for pid, toks in marking.items()
            if pid not in self.sinks and pid != self.source
        ))

    def supply(self) -> Token:
        """A fresh part from the endless supply: the declared raw part with
        its identity forgotten — no label, so an example drawn from the
        analysis does not call every part P1."""
        return Token(kind=self.raw.kind, data=MappingProxyType(
            {k: v for k, v in self.raw.data.items() if k != "label"}))

    def banned_in(self, marking: Marking) -> Set[str]:
        """The transitions a move rule bans in *marking*."""
        if not self.move_rules:
            return set()
        engine = self._load(marking)
        return ({tid for tid, when in self.bans.items() if engine.holds(when)}
                | {tid for tid, when in self.allows.items() if not engine.holds(when)})

    def describe(self, key: Key) -> str:
        """One line naming what sits where in an abstract state."""
        return " · ".join(f"{pid} {' '.join(_describe(t) for t in toks)}"
                          for pid, toks in key if toks)

    def _load(self, marking: Marking) -> PetriEngine:
        """Put *marking* into the scratch net; return an engine over it with
        the `@goal` gates lifted — the model is the physical envelope."""
        for pid, place in self._net.places.items():
            for tok in list(place.tokens):
                place.remove(tok)
            if pid not in self.sinks:
                for tok in marking.get(pid, ()):
                    place.add(tok)
        self._engine.instances.clear()
        self._engine.drain_events()
        return self._engine

    def _marking(self) -> Marking:
        return {pid: list(p.tokens) for pid, p in self._net.places.items()}

    # ------------------------------------------------------------------ #
    # Exploration                                                         #
    # ------------------------------------------------------------------ #
    def _successors(self, marking: Marking) -> List[Tuple[str, Marking, bool]]:
        """Every (transition, marking) one atomic firing leads to, and
        whether it delivered."""
        # Supply never runs dry: one fresh raw part, the same for every
        # firing tried from this state so token ids stay stable across reloads.
        marking = {**marking, self.source: [self.supply()]}
        choices = [(t.id, [tok.id for tok in consumed])
                   for t, bindings in self._load(marking).enabled_transitions()
                   for consumed, _ in bindings]
        out = []
        for tid, token_ids in choices:
            self._load(marking).fire(tid, token_ids)
            after = self._marking()
            out.append((tid, after, any(after[s] for s in self.delivers)))
        return out

    def _explore(self, start: Marking) -> Tuple[
            Dict[Key, Set[Move]], Set[Tuple[Key, Key]], Dict[Key, Marking]]:
        moves: Dict[Key, Set[Move]] = {}
        delivering: Set[Tuple[Key, Key]] = set()
        example = {self.key(start): start}
        frontier = [self.key(start)]
        while frontier:
            k = frontier.pop()
            if k in moves:
                continue
            if len(moves) >= self._max_states:
                raise ValueError(_unbounded(example, self._max_states,
                                            skip={self.source, *self.sinks}))
            moves[k] = set()
            for tid, after, delivered in self._successors(example[k]):
                k2 = self.key(after)
                moves[k].add((tid, k2))
                if delivered:
                    delivering.add((k, k2))
                if k2 not in example:
                    example[k2] = after
                    frontier.append(k2)
        return moves, delivering, example

    def blocked(self) -> Dict[Tuple[str, str], List[Key]]:
        """The moves the filter refuses, as (transition, reason) -> the safe
        states it is refused in. A move is refused where it leads out of
        the safe set: into a state a rule forbids, or one that is doomed."""
        groups: Dict[Tuple[str, str], List[Key]] = {}
        for k in sorted(self.safe):
            for tid, k2 in sorted(self.moves[k]):
                if tid in self.banned.get(k, ()):
                    reason = f"breaks {self.move_rules[tid]}"
                elif k2 in self.safe:
                    continue
                else:
                    reason = (f"breaks never {' & '.join(self.broken[k2])}"
                              if k2 in self.broken else "dooms the cell")
                groups.setdefault((tid, reason), []).append(k)
        return dict(sorted(groups.items()))

    def _removed_by(self, rule: str) -> List[Key]:
        return [k for k, hit in self.broken.items() if rule in hit]

    def _stranded(self) -> List[Key]:
        """Safe on the physics alone, doomed only by the rules."""
        return [k for k in self.moves
                if k not in self.broken and k in self.physics_safe and k not in self.safe]

    def report(self) -> str:
        """What the physics allows, what each rule removes, what is left."""
        lines = [f"{len(self.moves)} states the physics allows; "
                 f"{len(self.moves) - len(self.physics_safe)} doomed by the physics alone"]
        for rule in self.impossible:
            lines.append(f"  impossible {rule}: holds in every state")
        for rule in self.never:
            lines.append(f"  never {rule}: removes {len(self._removed_by(rule))} states")
        for tid, rule in self.move_rules.items():
            n = sum(tid in self.banned.get(k, ()) for k in self.safe)
            lines.append(f"  {rule}: bans it in {n} states")
        if self.never or self.move_rules:
            lines.append(f"{len(self.moves) - len(self.broken)} states left; "
                         f"{len(self._stranded())} of them doomed only by the rules")
        lines.append("the start can keep producing" if self.start in self.safe
                     else "THE START CANNOT KEEP PRODUCING under these rules")
        refused = self.blocked()
        if refused:
            lines.append("moves the workflow blocks:")
        for (tid, reason), states in refused.items():
            lines.append(f"  {tid}  {reason}  (in {len(states)} states), e.g.")
            lines.append(f"      {self.describe(_simplest(states))}")
        return "\n".join(lines)

    def summary(self) -> Dict[str, object]:
        """The report as data, each example a frame the UI can draw."""
        return {
            "scenario": self.scenario,
            "states": len(self.moves),
            "doomed_by_physics": len(self.moves) - len(self.physics_safe),
            "rules": [
                {"rule": rule, "removes": len(ks),
                 "example": self.frame(_simplest(ks)) if ks else None}
                for rule in self.never for ks in [self._removed_by(rule)]
            ],
            "bans": [
                {"transition": tid, "kind": "allow" if tid in self.allows else "never_fire",
                 "when": self.allows.get(tid, self.bans.get(tid)), "states": len(ks),
                 "example": self.frame(_simplest(ks), blocked={
                     tid: f"breaks {rule}"}) if ks else None}
                for tid, rule in self.move_rules.items()
                for ks in [[k for k in self.safe if tid in self.banned.get(k, ())]]
            ],
            "impossible": list(self.impossible),
            "stranded": len(self._stranded()),
            "start_can_produce": self.start in self.safe,
            "prefer": self.prefer,
            "blocked": [
                {"transition": tid, "reason": reason, "states": len(ks),
                 "example": self.frame(_simplest(ks), blocked={tid: reason})}
                for (tid, reason), ks in self.blocked().items()
            ],
        }

    def frame(self, key: Key, blocked: Optional[Dict[str, str]] = None) -> Dict[str, object]:
        """A state shaped like a history frame, so the UI draws it the way it
        draws a scrubbed one. `blocked` names a move to draw blocked — the move a
        refused-move example is about. Supply shows the one raw part the
        model keeps; delivered parts are not drawn."""
        snap = self._load(self._examples[key]).snapshot()
        marking = {p["id"]: [{**t, "age": 0} for t in p["tokens"]]
                   for p in snap["net"]["places"]}
        marking.update(snap["merge_marking"])
        return {"tick": 0, "marking": marking, "enabled": snap["enabled"],
                "instances": [], "blocked": blocked or {}, "description": self.describe(key)}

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

    def _outcome(self, engine: PetriEngine, transition_id: str,
                 token_ids: Sequence[str]) -> Optional[Tuple[Key, bool]]:
        """The state this firing leads to once everything running has landed,
        and whether it delivers; None if it is only enabled until then."""
        marking = self._projected(engine)
        # Supply is not part of the state: load only what this firing takes.
        source = marking[self.source]
        marking[self.source] = [t for t in source if t.id in token_ids] or source[:1]
        scratch = self._load(marking)
        try:
            scratch.fire(transition_id, list(token_ids))
        except RuntimeError:
            return None
        after = self._marking()
        return self.key(after), any(after[s] for s in self.delivers)

    def verdict(self, engine: PetriEngine, transition_id: str,
                token_ids: Sequence[str]) -> Optional[str]:
        """None if firing this binding leaves the cell able to keep
        producing; otherwise why not, in a sentence an operator can check."""
        if (transition_id in self.move_rules
                and transition_id in self.banned_in(self._projected(engine))):
            return f"would break {self.move_rules[transition_id]}"
        outcome = self._outcome(engine, transition_id, token_ids)
        if outcome is None:
            return "waits for a running instance to land first"
        after = outcome[0]
        if after in self.safe:
            return None
        if after in self.broken:
            return f"would break never {' & '.join(self.broken[after])}"
        if after in self.moves:
            return f"would doom the cell: {self.describe(after)}"
        return "leads to a state the analysis never reached"

    def filter(self, engine: PetriEngine,
               enabled: List[EnabledEntry]) -> List[EnabledEntry]:
        """The enabled set with every binding into an unsafe state removed."""
        return _keep(enabled, lambda tid, ids: self.verdict(engine, tid, ids) is None)

    def fewest_moves(self, engine: PetriEngine,
                 allowed: List[EnabledEntry]) -> List[EnabledEntry]:
        """Of the allowed moves, those on a shortest path to the next delivery.

        The simplest preference that rules out shuffling: every move it keeps
        brings the next delivery one move closer, so the cell cannot circle
        forever without producing. It narrows; a scheduler still picks."""
        here = self.to_delivery.get(self.key(self._projected(engine)))
        if here is None:
            return allowed

        def on_a_shortest_path(tid: str, ids: Sequence[str]) -> bool:
            outcome = self._outcome(engine, tid, ids)
            if outcome is None:
                return False
            after, delivered = outcome
            return (1 if delivered else 1 + self.to_delivery.get(after, here)) <= here

        return _keep(allowed, on_a_shortest_path)


def _transition_ticks(net: PetriNet, durations: Mapping[str, int]) -> Dict[str, int]:
    """Each transition's duration in ticks: the sum of its phases, a command
    phase taking what `durations` says its `device.command` takes.

    Every command a phase issues needs a duration, and every duration must be
    for a command some phase issues — a typo is refused, not ignored. A
    `$var` phase names whichever device the binding leases; it must take the
    same time on each device that could be leased. A manual phase is
    refused: an operator's time is not something to plan with."""
    bad = {k: v for k, v in durations.items() if not isinstance(v, int) or v < 0}
    if bad:
        raise ValueError(f"durations must be whole ticks, 0 or more: {bad}")
    used: Set[str] = set()
    ticks: Dict[str, int] = {}
    for t in net.transitions.values():
        total = 0
        for p in t.static_phases:
            if p.command is None:
                if p.manual:
                    raise ValueError(f"transition {t.id!r} phase {p.name!r} is manual: "
                                     f"an operator's time cannot be planned with")
                total += p.duration
                continue
            cmd = p.command
            devices = ([cmd.device_id] if not cmd.device_id.startswith("$") else
                       sorted(d for d, cmds in net.devices.items() if cmd.name in cmds))
            keys = [f"{d}.{cmd.name}" for d in devices]
            used.update(keys)
            missing = [k for k in keys if k not in durations]
            if missing:
                raise ValueError(f"transition {t.id!r}: no duration for {missing}")
            values = {durations[k] for k in keys}
            if len(values) > 1:
                raise ValueError(f"transition {t.id!r}: {cmd.device_id}.{cmd.name} takes "
                                 f"{sorted(values)} ticks depending on the device leased")
            total += values.pop()
        ticks[t.id] = total
    unknown = sorted(set(durations) - used)
    if unknown:
        raise ValueError(f"durations for commands no phase issues: {unknown}")
    return ticks


def _unbounded(examples: Mapping[Key, Marking], limit: int, skip: Set[str]) -> str:
    """Why a search passed its limit, naming the place most likely to blame:
    with endless supply, a place with no capacity can fill without end. The
    source and the sinks are not part of the state, so never to blame."""
    fullest: Dict[str, int] = {}
    for marking in examples.values():
        for pid, toks in marking.items():
            if pid not in skip:
                fullest[pid] = max(fullest.get(pid, 0), len(toks))
    pid = max(fullest, key=fullest.get)
    return (f"the state space passed {limit} states — with endless supply, a place "
            f"with no capacity can fill without end: {pid!r} reached "
            f"{fullest[pid]} tokens. Give it a capacity.")


def _parts(shape: Hashable) -> int:
    """Parts in a token shape: the non-resource tokens with nothing inside."""
    if shape[0] == "R":
        return 0
    return sum(_parts(p) for _, p in shape[3]) if shape[3] else 1


def _simplest(keys: Sequence[Key]) -> Key:
    """The easiest example to read: fewest parts in the cell, then fewest
    tokens — free resources count for less than work in flight."""
    return min(keys, key=lambda k: (sum(_parts(t) for _, toks in k for t in toks),
                                    sum(len(toks) for _, toks in k), k))


def _keep(enabled: List[EnabledEntry], test) -> List[EnabledEntry]:
    """The enabled set with only the bindings `test(transition_id, token_ids)`
    passes. Bindings that differ only in which interchangeable part they
    take lead to the same state, so each shape of binding is judged once."""
    judged: Dict[Hashable, bool] = {}
    out = []
    for t, bindings in enabled:
        kept = []
        for consumed, b in bindings:
            shape = (t.id, tuple(_shape(tok) for tok in consumed))
            if shape not in judged:
                judged[shape] = test(t.id, [tok.id for tok in consumed])
            if judged[shape]:
                kept.append((consumed, b))
        if kept:
            out.append((t, kept))
    return out


def list_workflows(directory: Path = WORKFLOW_DIR) -> Dict[str, Path]:
    return {p.stem: p for p in sorted(directory.glob("*.yaml"))}


def workflows_for(scenario_id: str, directory: Path = WORKFLOW_DIR) -> List[str]:
    """The workflows written for a net — read from their `net:` key alone,
    without analysing anything."""
    return [name for name, path in list_workflows(directory).items()
            if (yaml.safe_load(path.read_text()) or {}).get("net") == scenario_id]


def load_workflow(path: Path) -> SafeSet:
    """The safe set of the net a workflow names, trimmed by its rules."""
    raw = yaml.safe_load(path.read_text()) or {}
    unknown = set(raw) - WORKFLOW_KEYS
    if unknown:
        raise ValueError(f"{path.name}: unknown keys {sorted(unknown)} "
                         f"(known: {sorted(WORKFLOW_KEYS)})")
    scenarios = list_scenarios()
    if raw.get("net") not in scenarios:
        raise ValueError(f"{path.name}: net {raw.get('net')!r} is not a scenario "
                         f"(known: {sorted(scenarios)})")
    move_rules = {}
    for key in ("never_fire", "allow"):
        rules = raw.get(key) or {}
        if not isinstance(rules, Mapping):
            raise ValueError(f"{path.name}: {key} maps a transition to a predicate, "
                             f"got {rules!r}")
        move_rules[key] = {str(t): str(w) for t, w in rules.items()}
    return SafeSet(scenarios[raw["net"]], never=[str(r) for r in raw.get("never") or []],
                   prefer=raw.get("prefer"), durations=raw.get("durations"),
                   deliver=raw.get("deliver"), **move_rules,
                   impossible=[str(r) for r in raw.get("impossible") or []])


def main(argv: Optional[Sequence[str]] = None) -> None:
    """`python -m petri.safety NAME` — print a workflow's or a net's report."""
    workflows, scenarios = list_workflows(), list_scenarios()
    parser = argparse.ArgumentParser(prog="python -m petri.safety")
    parser.add_argument("name", choices=sorted({*workflows, *scenarios}),
                        metavar="NAME", help="a workflow, or a net for its physics alone")
    name = parser.parse_args(argv).name
    safe = (load_workflow(workflows[name]) if name in workflows
            else SafeSet(scenarios[name]))
    print(safe.report())
    if safe.ticks is not None:
        from .rhythm import Rhythm        # rhythm builds on this module
        rhythm = Rhythm(safe)
        print(rhythm.report())
        stock = len(load_scenario(safe.path).places[safe.source].tokens)
        if stock:
            print(rhythm.batch_report(stock))


def _moves_to_delivery(
    graph: Dict[Key, Set[Key]], safe: Set[Key], delivering: Set[Tuple[Key, Key]],
) -> Dict[Key, int]:
    """For each safe state, the fewest moves — the delivering one included,
    none leaving the safe set — until a part is delivered."""
    dist = {a: 1 for a, b in delivering if a in safe and b in safe}
    frontier = list(dist)
    preds: Dict[Key, List[Key]] = {}
    for a, succs in graph.items():
        if a in safe:
            for b in succs:
                if b in safe:
                    preds.setdefault(b, []).append(a)
    while frontier:
        nxt = []
        for b in frontier:
            for a in preds.get(b, ()):
                if a not in dist:
                    dist[a] = dist[b] + 1
                    nxt.append(a)
        frontier = nxt
    return dist


def _can_reach_a_delivering_cycle(
    graph: Dict[Key, Set[Key]], delivering: Set[Tuple[Key, Key]],
) -> Set[Key]:
    """States of *graph* that can reach a strongly connected component with
    a delivering edge inside it — the states that can produce forever."""
    component = _strongly_connected(graph)
    productive = {component[a] for a, b in delivering
                  if a in component and b in component and component[a] == component[b]}
    safe = {k for k in graph if component[k] in productive}
    preds: Dict[Key, List[Key]] = {k: [] for k in graph}
    for a, succs in graph.items():
        for b in succs:
            preds[b].append(a)
    frontier = list(safe)
    while frontier:
        for p in preds[frontier.pop()]:
            if p not in safe:
                safe.add(p)
                frontier.append(p)
    return safe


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

if __name__ == "__main__":
    main()
