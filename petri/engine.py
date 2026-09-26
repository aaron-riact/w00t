"""Engine: enabled-set, firing, transition instances, phase advancement.

Bindings are dict[var_name, Token] — produced by `enabled_bindings`,
consumed by `fire`, and used by output expressions (Ref / Pack) at
completion time. There are no callbacks: scenarios are pure data.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from itertools import product
import math
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
import uuid

from .events import Event, EventLog
from .net import (
    InputArc, MergeNode, OutputArc, Pack, PetriNet, Phase, Place, Ref,
    StateTransition, Transition, place_term,
)
from .tokens import ResourceToken, Token, pack as pack_tokens


class InstanceState(str, Enum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


# A binding maps variable names → consumed Tokens.
Binding = Mapping[str, Token]


def _token_contains_gated_resource(
    tok: Token, manual_resources: set[str],
) -> bool:
    """Recursively check whether `tok` (or any ResourceToken inside its parts)
    has an id in `manual_resources`."""
    if isinstance(tok, ResourceToken) and tok.resource_id in manual_resources:
        return True
    return any(
        _token_contains_gated_resource(part, manual_resources)
        for part in tok.parts.values()
    )


# --------------------------------------------------------------------------- #
# Transition instance                                                          #
# --------------------------------------------------------------------------- #

@dataclass
class TransitionInstance:
    """A live execution of a transition.

    Inputs are consumed at fire time (held in `binding`); outputs are
    produced on completion (assembled from `binding` per output arc).
    Phases run sequentially and `phase_remaining` ticks down to 0.
    A `manual` phase (or a phase backed by a device `command`) has
    `phase_remaining = -1` and is advanced only by explicit
    `complete_phase` calls.
    """
    id: str
    transition_id: str
    binding: Dict[str, Token]
    consumed: List[Token]
    # The concrete place each consumed token came from (a merge arc resolves
    # to one of its inputs) — where `return_tokens` puts it back.
    consumed_from: List[str] = field(default_factory=list)
    state: InstanceState = InstanceState.RUNNING
    phases: Tuple[Phase, ...] = ()
    phase_index: int = 0
    phase_remaining: int = 0
    started_at: int = 0
    finished_at: Optional[int] = None
    error: Optional[str] = None

    def to_dict(self, *, clock: int = 0) -> Dict[str, Any]:
        phases = self.phases
        phase = phases[self.phase_index]
        phase_duration = max(0, phase.duration)
        phase_elapsed = self._phase_elapsed(phase)
        total_duration = sum(max(0, p.duration) for p in phases)
        total_elapsed = sum(
            max(0, p.duration) for p in phases[:self.phase_index]
        ) + phase_elapsed
        return {
            "id": self.id,
            "transition_id": self.transition_id,
            "state": self.state.value,
            "phase_index": self.phase_index,
            "phase_name": phase.name,
            "phase_count": len(phases),
            "phases": [p.to_dict() for p in phases],
            "phase_remaining": self.phase_remaining,
            "phase_duration": phase_duration,
            "phase_elapsed": phase_elapsed,
            "total_duration": total_duration,
            "total_elapsed": min(total_elapsed, total_duration),
            "phase_manual": phase.manual,
            "phase_command": phase.command is not None,
            "binding": {k: PetriEngine._token_dict(v, clock) for k, v in self.binding.items()},
            "consumed": [PetriEngine._token_dict(t, clock) for t in self.consumed],
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
        }

    def _phase_elapsed(self, phase: Phase) -> int:
        if phase.manual or self.phase_remaining < 0:
            return 0
        return max(0, phase.duration - self.phase_remaining)


# --------------------------------------------------------------------------- #
# Engine                                                                      #
# --------------------------------------------------------------------------- #

class PetriEngine:
    """Holds a net + runtime state. Pure-Python, deterministic.

    Resource gates (`manual_resources`) is a set of resource_ids whose
    completion phases require explicit operator confirmation. The engine
    consults this set when a transition's binding includes a matching
    ResourceToken.
    """

    def __init__(self, net: PetriNet, *, history: bool = True) -> None:
        """`history=False` keeps no scrubber frames: a scratch engine that an
        analysis fires thousands of times would otherwise capture a full
        frame — every enabled binding — on every event, for nobody."""
        self.net = net
        self.events = EventLog()
        self._pending_events: List[Dict[str, Any]] = []
        self.instances: Dict[str, TransitionInstance] = {}
        self.clock: int = 0
        self.manual_resources: set[str] = set()
        # Latched decision-table state. `_goal` is the active goal value;
        # `_goal_rule_idx` is the rule that set it, so trigger-expiry knows
        # which `when` to re-check. The table is consulted only while no
        # goal is active.
        self._goal: Optional[str] = None
        self._goal_rule_idx: Optional[int] = None
        self._goal_override: bool = False
        self._validate_conditions()
        self._sync_goal()
        self._history: Optional[List[Dict[str, Any]]] = (
            [self._capture_history_frame()] if history else None)

    # ------------------------------------------------------------------ #
    # Merge resolution (OR-join virtual place)                            #
    # ------------------------------------------------------------------ #
    def _resolve_tokens(self, place_id: str) -> List[Token]:
        """Return tokens at *place_id* — regular place or merge view."""
        merge = self.net.merges.get(place_id)
        if merge is not None:
            return merge.tokens
        return self.net.places[place_id].tokens

    def _home_of(self, place_id: str, token: Token) -> str:
        """The concrete place holding *token* — for an arc on a merge, the
        merge input it sits in; the merge itself is only a view."""
        merge = self.net.merges.get(place_id)
        if merge is None:
            return place_id
        for pid in merge.inputs:
            if any(t.id == token.id for t in self.net.places[pid].tokens):
                return pid
        raise RuntimeError(
            f"token {token.id} not found in any input of merge {place_id}"
        )

    def _consume_from_place(self, place_id: str, token: Token) -> str:
        """Remove *token* from the owning place (resolving merges).

        Returns the concrete place the token was removed from — where
        `return_tokens` puts it back.
        """
        pid = self._home_of(place_id, token)
        self.net.places[pid].remove(token)  # Place.remove also cleans merge views
        return pid

    # ------------------------------------------------------------------ #
    # Capacity                                                            #
    # ------------------------------------------------------------------ #
    def _live_outputs(
        self, t: Transition, binding: Mapping[str, Token],
    ) -> List[OutputArc]:
        """The output arcs a binding will produce on — those whose guard holds."""
        return [arc for arc in t.produce
                if arc.guard is None or self._guard_matches(arc.guard, binding)]

    def _pending_arcs(self) -> Iterable[Tuple[TransitionInstance, OutputArc]]:
        """Every output arc a running instance will produce on at completion."""
        for inst in self.instances.values():
            if inst.state is InstanceState.RUNNING:
                t = self.net.transitions[inst.transition_id]
                for arc in self._live_outputs(t, inst.binding):
                    yield inst, arc

    def pending_outputs(self) -> List[Tuple[str, Token]]:
        """What the marking gains when every running instance completes, as
        (place, token) pairs. Completion only adds, so the order running
        instances finish in does not change the sum."""
        return [(arc.place, self._materialise(arc, inst.binding))
                for inst, arc in self._pending_arcs()]

    def _room(self, place_id: str) -> float:
        """Free slots in a place: capacity, less the tokens in it, less the
        tokens running instances will deposit there on completion.

        A running instance's outputs are promised the moment it fires, so a
        part never finds its destination taken when it arrives."""
        capacity = self.net.places[place_id].capacity
        if capacity is None:
            return math.inf
        promised = sum(1 for _, arc in self._pending_arcs() if arc.place == place_id)
        return capacity - len(self.net.places[place_id].tokens) - promised

    def _outputs_short(
        self, t: Transition, consumed: Sequence[Token],
        binding: Mapping[str, Token],
    ) -> Set[str]:
        """The bounded output places without room for this binding,
        counting the slots its own consumption frees."""
        need = Counter(arc.place for arc in self._live_outputs(t, binding)
                       if self.net.places[arc.place].capacity is not None)
        if not need:
            return set()
        freed = Counter(self._home_of(arc.place, tok)
                        for arc, tok in zip(t.consume, consumed))
        return {pid for pid, n in need.items() if self._room(pid) + freed[pid] < n}

    def _merge_marking(self, merge_id: str) -> List[Dict[str, Any]]:
        """Tokens visible at a merge node, serialised."""
        return [self._token_dict(t, self.clock) for t in self.net.merges[merge_id].tokens]

    # ------------------------------------------------------------------ #
    # History snapshots                                                  #
    # ------------------------------------------------------------------ #
    def _capture_history_frame(self) -> Dict[str, Any]:
        marking = {
            pid: [self._token_dict(tok, self.clock) for tok in p.tokens]
            for pid, p in self.net.places.items()
        }
        # Add virtual merge-node markings.
        for mid in self.net.merges:
            marking[mid] = self._merge_marking(mid)
        return {
            "tick": self.clock,
            "marking": marking,
            "enabled": self._enabled_snapshot(),
            "instances": [
                inst.to_dict(clock=self.clock)
                # Snapshot readers do not hold the session lock, so copy the
                # view: a device command completing on the event loop mutates
                # `instances` and would otherwise resize it mid-iteration.
                for inst in list(self.instances.values())
            ],
        }

    def _record_event(self, event: Event) -> Event:
        # Every marking change flows through here — the one point where the
        # goal latch may move, so the frame below captures the synced state.
        self._sync_goal()
        self.events.append(event)
        self._pending_events.append(event.to_dict())
        if self._history is not None:
            self._history.append(self._capture_history_frame())
        return event

    def history_frame(self, seq: int) -> Dict[str, Any]:
        if self._history is None:
            raise IndexError("this engine keeps no history")
        idx = seq + 1
        if idx < 0 or idx >= len(self._history):
            raise IndexError(f"no history frame for seq={seq}")
        return self._history[idx]

    # ------------------------------------------------------------------ #
    # Enabled bindings                                                    #
    # ------------------------------------------------------------------ #
    def _arc_options(self, arc: InputArc) -> List[Tuple[Token, Dict[str, Token]]]:
        """The tokens an input arc could take right now, each with the
        variables it binds."""
        options: List[Tuple[Token, Dict[str, Token]]] = []
        for tok in self._resolve_tokens(arc.place):
            if tok.age(self.clock) < arc.min_age:
                continue  # dwell-time guard not yet satisfied
            local: Dict[str, Token] = {arc.bind: tok}
            if arc.unpack:
                if not all(role in tok.parts
                           for role in arc.unpack
                           if role not in arc.optional_roles):
                    continue
                for role, var in arc.unpack.items():
                    if role in tok.parts:
                        local[var] = tok.parts[role]
            options.append((tok, local))
        return options

    @staticmethod
    def _combos(
        per_arc: List[List[Tuple[Token, Dict[str, Token]]]],
    ) -> Iterable[Tuple[List[Token], Dict[str, Token]]]:
        """Every way to pick one option per arc: distinct tokens, and each
        variable bound to one token."""
        for combo in product(*per_arc):
            tokens = [tok for tok, _ in combo]
            if len({id(tok) for tok in tokens}) != len(tokens):
                continue
            merged: Dict[str, Token] = {}
            ok = True
            for _, local in combo:
                for k, v in local.items():
                    if k in merged and merged[k] is not v:
                        ok = False
                        break
                    merged[k] = v
                if not ok:
                    break
            if ok:
                yield tokens, merged

    def enabled_bindings(
        self, t: Transition,
    ) -> List[Tuple[List[Token], Dict[str, Token]]]:
        """Return [(consumed_tokens, var_binding), …] enabled right now."""
        if not t.consume:
            return [([], {})] if t.guard({}) else []
        per_arc = [self._arc_options(arc) for arc in t.consume]
        if not all(per_arc):
            return []
        return [
            (tokens, merged) for tokens, merged in self._combos(per_arc)
            if self._check_condition(t, merged)
            and t.guard(MappingProxyType(merged))
            and not self._outputs_short(t, tokens, merged)
        ]

    def needs(self, t: Transition) -> Dict[str, List[Any]]:
        """What a move needs, each need with whether it is met now — so a
        person can see why a move that is not enabled waits.

        `take`: a token in each input place. `when`: the condition, as its
        alternatives, each a list of terms; a term about a bound token
        (`$part.state=raw`) is met if some way of taking the inputs meets
        it, and unknown (None) while there is nothing to take. `room`: space
        in each bounded output place, for some way of taking the inputs.
        Every need can be met on its own while no single way of taking the
        inputs meets them all; the move then still waits."""
        per_arc = [self._arc_options(arc) for arc in t.consume]
        combos = list(self._combos(per_arc)) if all(per_arc) else []

        def met(term: str) -> Optional[bool]:
            if place_term(term) is not None or term.strip().startswith("@goal"):
                return self._eval_condition_term(term, {})
            if not combos:
                return None
            return any(self._eval_condition_term(term, b) for _, b in combos)

        bounded = list(dict.fromkeys(
            arc.place for arc in t.produce
            if self.net.places[arc.place].capacity is not None))
        short = [self._outputs_short(t, toks, b) for toks, b in combos]
        return {
            "take": [{"place": arc.place, "met": bool(opts)}
                     for arc, opts in zip(t.consume, per_arc)],
            "when": [[{"term": term.strip(), "met": met(term)} for term in alt.split(",")]
                     for alt in t.condition.split("|")] if t.condition else [],
            "room": [{"place": pid, "met": any(pid not in s for s in short)}
                     for pid in bounded] if combos else [],
        }

    # ------------------------------------------------------------------ #
    # Goal latch (decision table)                                        #
    # ------------------------------------------------------------------ #
    def _validate_conditions(self) -> None:
        """Check every condition and the goal table for consistency.

        Every `@goal VALUE` in a condition must name a goal the table can
        produce, and every table value must be gated on by some transition
        (otherwise a latched goal would stall the pump). Rule `when`
        predicates must be global — no binding variables. Every term of
        every condition must name a real place or a bound variable.
        """
        table_values = {rule.goal for rule in self.net.goals}
        referenced: set[str] = set()
        for t in self.net.transitions.values():
            if not t.condition:
                continue
            for or_term in t.condition.split("|"):
                for term in or_term.split(","):
                    s = term.strip()
                    if s.startswith("@goal"):
                        referenced.add(s[len("@goal"):].strip())
        for value in referenced:
            if value not in table_values:
                raise ValueError(f"condition references unknown goal {value!r}")
        for value in table_values:
            if value not in referenced:
                raise ValueError(f"goal {value!r} has no transition gated on it")
        for idx, rule in enumerate(self.net.goals):
            self._validate_condition(rule.when, f"goal rule {idx} ({rule.goal!r})")
        for t in self.net.transitions.values():
            if t.condition:
                self._validate_condition(
                    t.condition, f"transition {t.id!r}", t.bound_vars())

    def _validate_condition(
        self, cond: str, where: str, bound: Optional[set[str]] = None,
    ) -> None:
        """Every term must name something that exists — a place or merge for
        a marking term, a variable the transition binds for a binding term.

        Mirrors `_eval_condition_term`, where a misnamed place does not fail:
        `?!staton.part` falls through to a binding lookup and holds forever.
        `bound=None` is a goal rule's global predicate: no binding terms.
        """
        def place(pid: str, term: str) -> None:
            if pid not in self.net.places and pid not in self.net.merges:
                raise ValueError(f"{where}: term {term!r} names unknown place {pid!r}")

        def var(name: str, term: str) -> None:
            if bound is None:
                raise ValueError(
                    f"{where}: term {term!r} names a binding variable; a "
                    f"global predicate names a place role (?place.role)")
            if name not in bound:
                raise ValueError(
                    f"{where}: term {term!r} names unbound variable {name!r} "
                    f"(binds: {sorted(bound)})")

        for or_term in cond.split("|"):
            for raw in or_term.split(","):
                t = raw.strip()
                if not t:
                    raise ValueError(f"{where}: empty term in condition {cond!r}")
                if t.startswith("@goal"):
                    if bound is None:
                        raise ValueError(f"{where}: term {t!r} is not a global predicate")
                elif t.startswith("?"):
                    body = t[2:] if t.startswith("?!") else t[1:]
                    if "." in body:
                        place(self._split_role_term(body)[0], t)
                    else:
                        var(body, t)
                elif t.startswith("!"):
                    place(t[1:], t)
                elif t.startswith("$"):
                    body = t[1:]
                    var_part, sep, _ = body.partition("=")
                    words = body.split(maxsplit=1)
                    if sep and "." in var_part:
                        var(var_part.split(".", 1)[0], t)
                    elif len(words) == 2:
                        var(words[0], t)
                    else:
                        raise ValueError(
                            f"{where}: term {t!r} is neither $var.attr=value "
                            f"nor $var resource_id")
                else:
                    place(t, t)

    def _sync_goal(self) -> None:
        """Latch the goal from the decision table, or expire it.

        Runs on mutation (`_record_event`), never on a read: which
        transitions are enabled must not depend on how many times the
        state has been observed. Expiry and re-latch happen in one call —
        a latched goal clears when its own rule's `when` stops holding
        (trigger-expiry), and the table is then consulted immediately
        (first match wins), so one mutation converges to the new goal.
        `_goal_override` bypasses gating but not latching.
        """
        if not self.net.goals:
            self._goal = None
            self._goal_rule_idx = None
            return
        if self._goal is not None and self._goal_rule_idx is not None:
            rule = self.net.goals[self._goal_rule_idx]
            if not self._check_condition_str(rule.when, {}):
                self._goal = None
                self._goal_rule_idx = None
        if self._goal is None:
            for idx, rule in enumerate(self.net.goals):
                if self._check_condition_str(rule.when, {}):
                    self._goal = rule.goal
                    self._goal_rule_idx = idx
                    break

    @property
    def goal(self) -> Optional[str]:
        return self._goal

    @property
    def goal_override(self) -> bool:
        return self._goal_override

    def set_goal_override(self, enabled: bool) -> None:
        """When on, every `@goal` term is satisfied — the goal gate is
        lifted and conditions reduce to their physical checks."""
        self._goal_override = bool(enabled)

    def _place_tokens(self, pid: str) -> List[Token]:
        merge = self.net.merges.get(pid)
        return merge.tokens if merge is not None else self.net.places[pid].tokens

    @staticmethod
    def _part_matches_identity(part: Token, identity: str) -> bool:
        if isinstance(part, ResourceToken):
            return part.resource_id == identity
        return part.data.get("label") == identity

    @staticmethod
    def _split_role_term(body: str) -> Tuple[str, str, Optional[str], str]:
        """Split `place.role`, `place.role=id`, or `place.role.attr=value`
        into (place, role, attr, value). `attr` is None for the first two."""
        role_part, _, value = body.partition("=")
        segs = role_part.split(".")
        place = segs[0]
        role = segs[1] if len(segs) > 1 else ""
        attr = ".".join(segs[2:]) if len(segs) > 2 else None
        return place, role, attr, value

    def _any_place_role(
        self, place: str, role: str, identity: Optional[str] = None,
        attr: Optional[str] = None, value: Optional[Any] = None,
    ) -> bool:
        """True if some token in *place* has a part under *role* — optionally
        whose identity (resource_id / label) equals *identity* or whose
        data[attr] equals *value*."""
        for tok in self._place_tokens(place):
            part = tok.parts.get(role)
            if part is None:
                continue
            if identity is not None and not self._part_matches_identity(part, identity):
                continue
            if attr is not None and part.data.get(attr) != value:
                continue
            return True
        return False

    def _eval_condition_term(self, term: str, binding: Mapping[str, Token]) -> bool:
        t = term.strip()
        if t.startswith("@goal"):
            value = t[len("@goal"):].strip()
            if not value:
                return False
            return self._goal_override or self._goal == value
        if t.startswith("?!"):
            body = t[2:]
            if "." in body:
                place, role, attr, value = self._split_role_term(body)
                if place in self.net.places or place in self.net.merges:
                    if attr is not None:
                        return not self._any_place_role(place, role, attr=attr, value=value)
                    if value:
                        return not self._any_place_role(place, role, identity=value)
                    return not self._any_place_role(place, role)
            return body not in binding
        if t.startswith("?"):
            body = t[1:]
            if "." in body:
                place, role, attr, value = self._split_role_term(body)
                if place in self.net.places or place in self.net.merges:
                    if attr is not None:
                        return self._any_place_role(place, role, attr=attr, value=value)
                    if value:
                        return self._any_place_role(place, role, identity=value)
                    return self._any_place_role(place, role)
            return body in binding
        if t.startswith("!"):
            return len(self._place_tokens(t[1:])) == 0
        if t.startswith("$"):
            body = t[1:]
            var_part, sep, value = body.partition("=")
            if sep and "." in var_part:
                var, attr = var_part.split(".", 1)
                tok = binding.get(var)
                return tok is not None and tok.data.get(attr) == value
            parts = body.split(maxsplit=1)
            if len(parts) == 2:
                var_name, resource_id = parts[0].strip(), parts[1].strip()
                tok = binding.get(var_name)
                if tok is not None:
                    return self._resource_id_matches(tok, resource_id)
            return False
        return bool(self._place_tokens(t))

    def _check_condition_str(self, condition: str, binding: Mapping[str, Token]) -> bool:
        if not condition:
            return True
        return any(
            all(self._eval_condition_term(term, binding) for term in or_term.split(","))
            for or_term in condition.split("|")
        )

    def holds(self, predicate: str) -> bool:
        """Whether a global predicate — the grammar of a goal rule's `when`:
        places and place roles, no binding variables — holds on the marking.
        Raises ValueError if the predicate names anything that does not exist."""
        self._validate_condition(predicate, f"predicate {predicate!r}")
        return self._check_condition_str(predicate, {})

    def _check_condition(self, t: Transition, binding: Mapping[str, Token]) -> bool:
        return self._check_condition_str(t.condition, binding)

    def enabled_transitions(
        self,
    ) -> List[Tuple[Transition, List[Tuple[List[Token], Dict[str, Token]]]]]:
        return [
            (t, bindings)
            for t in self.net.transitions.values()
            if (bindings := self.enabled_bindings(t))
        ]

    # ------------------------------------------------------------------ #
    # Firing                                                              #
    # ------------------------------------------------------------------ #
    def fire(
        self,
        transition_id: str,
        token_ids: Optional[Sequence[str]] = None,
    ) -> TransitionInstance:
        t = self.net.transitions[transition_id]
        self._sync_goal()
        bindings = self.enabled_bindings(t)
        if not bindings:
            raise RuntimeError(f"transition '{transition_id}' is not enabled")

        consumed, binding = bindings[0]
        if token_ids is not None:
            wanted = list(token_ids)
            for cands, b in bindings:
                if [tok.id for tok in cands] == wanted:
                    consumed, binding = cands, b
                    break
            else:
                raise RuntimeError(
                    f"requested binding {wanted} is not enabled for '{transition_id}'"
                )

        # Bind phases before consuming, so a bad `$var` reference leaves the
        # marking untouched. The engine owns this: it resolved the binding,
        # so it binds the phases — one derivation, no caller round-trip.
        inst_phases = tuple(p.bind(binding) for p in t.static_phases)

        consumed_from = [
            self._consume_from_place(arc.place, tok)
            for arc, tok in zip(t.consume, consumed)
        ]

        inst = TransitionInstance(
            id=uuid.uuid4().hex[:8],
            transition_id=t.id,
            binding=dict(binding),
            consumed=list(consumed),
            consumed_from=consumed_from,
            phases=inst_phases,
            started_at=self.clock,
        )
        inst.phase_remaining = self._initial_remaining(inst_phases[0])
        self.instances[inst.id] = inst

        self._record_event(Event(
            type="transition_fired",
            t=self.clock,
            payload={
                "instance_id": inst.id,
                "transition_id": t.id,
                "consumed": [self._token_dict(tok, self.clock) for tok in consumed],
                "binding": {k: self._token_dict(v, self.clock) for k, v in binding.items()},
                "phase": inst_phases[0].name,
            },
        ))
        # Instant completion only when nothing anywhere in the phase list
        # needs time, an operator, a device, or a gated resource — a later
        # manual/command phase is still a gate, not a zero duration.
        if (all(not p.manual and p.command is None and p.duration <= 0
                for p in inst_phases)
                and not self._is_resource_gated(inst)):
            self._complete(inst)
        return inst

    def _initial_remaining(self, phase: Phase) -> int:
        if phase.manual or phase.command is not None:
            return -1
        return phase.duration

    # ------------------------------------------------------------------ #
    # Phase advancement                                                   #
    # ------------------------------------------------------------------ #
    def tick(self) -> int:
        """Advance the engine clock by one tick.

        Tick advances the clock and progresses every running instance's
        current phase.  It does NOT age tokens — a token's age at any
        tick is simply `clock - birthday`.  Tick never fires new
        transitions; firing is an explicit, separate verb (`fire`). This
        separation is what lets a UI advance time (e.g. to satisfy a
        `min_age` dwell guard) without provoking unrelated transitions.
        """
        self.clock += 1
        for inst in list(self.instances.values()):
            if inst.state is not InstanceState.RUNNING:
                continue
            phase = inst.phases[inst.phase_index]
            # Manual phases, device-command phases, and operator-gated
            # resources stall on tick.
            if (phase.manual or phase.command is not None
                    or self._is_resource_gated(inst)):
                continue
            inst.phase_remaining -= 1
            if inst.phase_remaining > 0:
                continue
            self._advance_or_complete(inst)
        return self.clock

    def complete_phase(self, instance_id: str) -> None:
        """Operator-confirms the current phase finished.

        Refuses a command-backed phase: the device running the command owns
        its completion (`complete_command_phase`), and an operator confirm
        while hardware moves would advance the net past reality.
        """
        inst = self.instances[instance_id]
        if inst.state is not InstanceState.RUNNING:
            raise RuntimeError(f"instance '{instance_id}' is not running")
        phase = inst.phases[inst.phase_index]
        if phase.command is not None:
            raise RuntimeError(
                f"phase '{phase.name}' of instance '{instance_id}' is "
                f"device-owned; it completes when its command does"
            )
        self._advance_or_complete(inst)

    def complete_command_phase(self, instance_id: str) -> None:
        """The device reports its command finished — advance past it.

        Requires the current phase to carry a command: if the instance is
        on any other phase, the command this call answers is not the one
        the net is waiting on, and advancing would skip a phase.
        """
        inst = self.instances[instance_id]
        if inst.state is not InstanceState.RUNNING:
            raise RuntimeError(f"instance '{instance_id}' is not running")
        if inst.phases[inst.phase_index].command is None:
            raise RuntimeError(
                f"instance '{instance_id}' is not on a command phase"
            )
        self._advance_or_complete(inst)

    def _advance_or_complete(self, inst: TransitionInstance) -> None:
        if inst.phase_index + 1 < len(inst.phases):
            inst.phase_index += 1
            inst.phase_remaining = self._initial_remaining(inst.phases[inst.phase_index])
            self._record_event(Event(
                type="phase_advanced",
                t=self.clock,
                payload={
                    "instance_id": inst.id,
                    "phase_index": inst.phase_index,
                    "phase": inst.phases[inst.phase_index].name,
                },
            ))
        else:
            self._complete(inst)

    def _is_resource_gated(self, inst: TransitionInstance) -> bool:
        """True iff any consumed ResourceToken (including inside composites)
        is operator-gated."""
        if not self.manual_resources:
            return False
        return any(
            _token_contains_gated_resource(tok, self.manual_resources)
            for tok in inst.binding.values()
        )

    # ------------------------------------------------------------------ #
    # Failure                                                            #
    # ------------------------------------------------------------------ #
    def fail(self, instance_id: str, reason: str) -> None:
        """Mark a running instance failed. It keeps what it consumed.

        After a failed command the engine cannot know where the part really
        is — an earlier command phase may already have moved it — so it
        asserts nothing: the tokens stay with the instance, the transition
        cannot fire again on them, and the resources it leased stay leased.
        The operator adjudicates (`return_tokens`).
        """
        inst = self.instances[instance_id]
        if inst.state is not InstanceState.RUNNING:
            raise RuntimeError(f"instance '{instance_id}' is not running")
        inst.state = InstanceState.FAILED
        inst.error = reason
        inst.finished_at = self.clock
        self._record_event(Event(
            type="transition_failed",
            t=self.clock,
            payload={"instance_id": inst.id, "reason": reason},
        ))

    def return_tokens(self, instance_id: str) -> None:
        """The operator's verdict on a failure: the cell is as it was.

        Puts the failed instance's consumed tokens back in the places they
        came from, with their pre-fire ages, and resolves the instance — it
        leaves the live set; the event log keeps its record. All or nothing:
        a place that has filled up since refuses before any token moves.
        """
        inst = self.instances[instance_id]
        if inst.state is not InstanceState.FAILED:
            raise RuntimeError(f"instance '{instance_id}' has not failed")
        for pid, n in Counter(inst.consumed_from).items():
            if self._room(pid) < n:
                raise RuntimeError(
                    f"place '{pid}' has no room to take back the tokens of "
                    f"instance '{instance_id}'"
                )
        for pid, tok in zip(inst.consumed_from, inst.consumed):
            self.net.places[pid].add(tok)
        del self.instances[inst.id]
        self._record_event(Event(
            type="tokens_returned",
            t=self.clock,
            payload={"instance_id": inst.id, "transition_id": inst.transition_id},
        ))

    # ------------------------------------------------------------------ #
    # Output materialisation                                             #
    # ------------------------------------------------------------------ #
    def _guard_matches(self, guard: str, binding: Mapping[str, Token]) -> bool:
        """True if the guard condition is satisfied.

        ``?name``  → true iff variable *name* is bound (present in binding).
        ``?!name`` → true iff variable *name* is *not* bound.
        Otherwise → true if any token in *binding* has resource_id == *guard*
        (legacy resource-ID routing).
        """
        if guard.startswith("?"):
            var = guard.removeprefix("?!") if "!" in guard else guard[1:]
            return (var in binding) if "!" not in guard else (var not in binding)
        for tok in binding.values():
            if self._resource_id_matches(tok, guard):
                return True
        return False

    @staticmethod
    def _resource_id_matches(tok: Token, guard: str) -> bool:
        if isinstance(tok, ResourceToken) and tok.resource_id == guard:
            return True
        if tok.is_composite:
            return any(
                PetriEngine._resource_id_matches(part, guard)
                for part in tok.parts.values()
            )
        return False

    def _complete(self, inst: TransitionInstance) -> None:
        t = self.net.transitions[inst.transition_id]
        # Build every output before depositing any, so a materialisation
        # error leaves the marking untouched rather than half-produced.
        produced: List[Tuple[str, Token]] = [
            (arc.place, self._materialise(arc, inst.binding).at_age_zero(self.clock))
            for arc in self._live_outputs(t, inst.binding)
        ]
        for pid, tok in produced:
            self.net.places[pid].add(tok)
        inst.state = InstanceState.DONE
        inst.finished_at = self.clock
        # A done instance is history, not state: its outputs are in the
        # marking and its record is the transition_completed event. Keeping
        # it would grow `instances` — and every tick, dispatch scan, frame
        # and snapshot over it — for the life of the run. FAILED instances
        # stay until the operator resolves them (`return_tokens`): they
        # still hold what they consumed.
        del self.instances[inst.id]
        self._record_event(Event(
            type="transition_completed",
            t=self.clock,
            payload={
                "instance_id": inst.id,
                "transition_id": t.id,
                "produced": [
                    {"place": pid, "token": self._token_dict(tok, self.clock)}
                    for pid, tok in produced
                ],
            },
        ))

    @staticmethod
    def _resolve_var(name: str, binding: Mapping[str, Token]) -> Token:
        """Look up *name* in *binding*, traversing `.`-separated part paths.

        ``held.part`` → binding["held"].parts["part"]
        ``held.a.b``  → binding["held"].parts["a"].parts["b"]
        """
        parts = name.split(".")
        tok = binding[parts[0]]
        for seg in parts[1:]:
            tok = tok.parts[seg]
        return tok

    @staticmethod
    def _apply_transition(
        expr: StateTransition, binding: Mapping[str, Token],
    ) -> Optional[Token]:
        """Advance the bound token's attribute through the transition table.
        Absent attribute or unknown current value leaves it untouched."""
        if expr.ref.split(".")[0] not in binding:
            return None  # optional role was absent — skip the role
        tok = PetriEngine._resolve_var(expr.ref, binding)
        current = tok.data.get(expr.attr)
        nxt = expr.table.get(current) if current is not None else None
        if nxt is None:
            return tok
        return tok.with_data(**{expr.attr: nxt})

    @staticmethod
    def _materialise(arc: OutputArc, binding: Mapping[str, Token]) -> Token:
        if isinstance(arc.expr, Ref):
            return PetriEngine._resolve_var(arc.expr.name, binding)
        if isinstance(arc.expr, StateTransition):
            tok = PetriEngine._apply_transition(arc.expr, binding)
            if tok is None:
                raise KeyError(f"state transition {arc.expr.ref!r} is not bound")
            return tok
        # Pack: build a composite from bound variables.  Skip roles whose
        # variable is absent (e.g. an optional unpack role was missing).
        # A tuple of variables means "first one that is bound wins" — the
        # pass-through fallback keeps prior content when nothing advanced.
        # A StateTransition advances one attribute of the bound token.
        items: Dict[str, Token] = {}
        for role, var in arc.expr.roles.items():
            if isinstance(var, StateTransition):
                tok = PetriEngine._apply_transition(var, binding)
                if tok is not None:
                    items[role] = tok
                continue
            candidates = var if isinstance(var, tuple) else (var,)
            for cand in candidates:
                if cand.split(".")[0] in binding:
                    items[role] = PetriEngine._resolve_var(cand, binding)
                    break
        return pack_tokens(items, kind=arc.expr.kind)

    # ------------------------------------------------------------------ #
    # Snapshot for UI                                                    #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _token_dict(tok: Token, clock: int) -> Dict[str, Any]:
        d = tok.to_dict()
        d["age"] = tok.age(clock)
        return d

    def _enabled_snapshot(self) -> List[Dict[str, Any]]:
        return [
            {
                "transition_id": t.id,
                "bindings": [
                    {
                        "tokens": [self._token_dict(tok, self.clock) for tok in cands],
                        "vars": {k: self._token_dict(v, self.clock) for k, v in b.items()},
                    }
                    for cands, b in bindings
                ],
            }
            for t, bindings in self.enabled_transitions()
        ]

    def drain_events(self) -> List[Dict[str, Any]]:
        """Hand over the events recorded since the last drain.

        One consumer owns this — the Session's publish fan-out, which
        attaches the delta to the snapshot it broadcasts. Everything else
        reads `snapshot()`, which is a pure read: a GET or a second
        subscriber must not steal deltas from the stream.
        """
        pending = self._pending_events
        self._pending_events = []
        return pending

    def snapshot(self) -> Dict[str, Any]:
        enabled = self._enabled_snapshot()
        ready = {e["transition_id"] for e in enabled}
        return {
            "tick": self.clock,
            "net": self.net.to_dict(),
            "instances": [
                inst.to_dict(clock=self.clock)
                # Snapshot readers do not hold the session lock, so copy the
                # view: a device command completing on the event loop mutates
                # `instances` and would otherwise resize it mid-iteration.
                for inst in list(self.instances.values())
            ],
            "enabled": enabled,
            # Why each move that cannot start waits: the Details panel's.
            "needs": {tid: self.needs(t) for tid, t in self.net.transitions.items()
                      if tid not in ready},
            "event_count": len(self.events),
            # Event deltas are attached by the publisher (`drain_events`);
            # a snapshot is a pure read and carries none of its own.
            "events": [],
            "manual_resources": sorted(self.manual_resources),
            "goal": self._goal,
            "goal_override": self._goal_override,
            "merge_marking": {
                mid: self._merge_marking(mid)
                for mid in self.net.merges
            },
        }

    def set_manual_resource(self, resource_id: str, manual: bool) -> None:
        if manual:
            self.manual_resources.add(resource_id)
        else:
            self.manual_resources.discard(resource_id)
