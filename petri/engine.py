"""Engine: enabled-set, firing, transition instances, phase advancement.

Bindings are dict[var_name, Token] — produced by `enabled_bindings`,
consumed by `fire`, and used by output expressions (Ref / Pack) at
completion time. There are no callbacks: scenarios are pure data.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from itertools import product
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
import uuid

from .events import Event, EventLog
from .net import (
    InputArc, MergeNode, OutputArc, Pack, PetriNet, Phase, Place, Ref,
    Transition,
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
    A `manual` phase has `phase_remaining = -1` and is advanced only by
    explicit `complete_phase` calls.
    """
    id: str
    transition_id: str
    binding: Dict[str, Token]
    consumed: List[Token]
    state: InstanceState = InstanceState.RUNNING
    phase_index: int = 0
    phase_remaining: int = 0
    started_at: int = 0
    finished_at: Optional[int] = None
    error: Optional[str] = None

    def to_dict(self, transition: Transition, *, clock: int = 0) -> Dict[str, Any]:
        # phase_index may be out of bounds if the transition's phases were
        # restored after instance completion (e.g. WorldPhaseDriver replaced
        # resolved primitives with the shorter YAML originals).  Clamp to the
        # last phase for display so the snapshot doesn't crash.
        idx = min(self.phase_index, len(transition.phases) - 1) if transition.phases else 0
        phase = transition.phases[idx]
        phase_duration = max(0, phase.duration)
        phase_elapsed = self._phase_elapsed(phase)
        total_duration = sum(max(0, p.duration) for p in transition.phases)
        total_elapsed = sum(
            max(0, p.duration) for p in transition.phases[:self.phase_index]
        ) + phase_elapsed
        return {
            "id": self.id,
            "transition_id": self.transition_id,
            "state": self.state.value,
            "phase_index": self.phase_index,
            "phase_name": phase.name,
            "phase_count": len(transition.phases),
            "phase_remaining": self.phase_remaining,
            "phase_duration": phase_duration,
            "phase_elapsed": phase_elapsed,
            "total_duration": total_duration,
            "total_elapsed": min(total_elapsed, total_duration),
            "phase_manual": phase.manual,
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
    ResourceToken; phases tagged with `auto_only=True` ignore it.
    """

    def __init__(self, net: PetriNet) -> None:
        self.net = net
        self.events = EventLog()
        self._pending_events: List[Dict[str, Any]] = []
        self.instances: Dict[str, TransitionInstance] = {}
        self.clock: int = 0
        self.manual_resources: set[str] = set()
        self._history: List[Dict[str, Any]] = [self._capture_history_frame()]

    # ------------------------------------------------------------------ #
    # Merge resolution (OR-join virtual place)                            #
    # ------------------------------------------------------------------ #
    def _resolve_tokens(self, place_id: str) -> List[Token]:
        """Return tokens at *place_id* — regular place or merge view."""
        merge = self.net.merges.get(place_id)
        if merge is not None:
            return merge.tokens
        return self.net.places[place_id].tokens

    def _consume_from_place(self, place_id: str, token: Token) -> None:
        """Remove *token* from the owning place (resolving merges)."""
        merge = self.net.merges.get(place_id)
        if merge is None:
            self.net.places[place_id].remove(token)
            return
        for pid in merge.inputs:
            p = self.net.places[pid]
            if any(t.id == token.id for t in p.tokens):
                p.remove(token)  # Place.remove also cleans merge view
                return
        raise RuntimeError(
            f"token {token.id} not found in any input of merge {place_id}"
        )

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
                inst.to_dict(self.net.transitions[inst.transition_id], clock=self.clock)
                for inst in self.instances.values()
            ],
        }

    def _record_event(self, event: Event) -> Event:
        self.events.append(event)
        self._pending_events.append(event.to_dict())
        self._history.append(self._capture_history_frame())
        return event

    def history_frame(self, seq: int) -> Dict[str, Any]:
        idx = seq + 1
        if idx < 0 or idx >= len(self._history):
            raise IndexError(f"no history frame for seq={seq}")
        return self._history[idx]

    # ------------------------------------------------------------------ #
    # Enabled bindings                                                    #
    # ------------------------------------------------------------------ #
    def enabled_bindings(
        self, t: Transition,
    ) -> List[Tuple[List[Token], Dict[str, Token]]]:
        """Return [(consumed_tokens, var_binding), …] enabled right now."""
        if not t.consume:
            return [([], {})] if t.guard({}) else []

        # For each input arc, list (token, partial_binding) candidates.
        per_arc: List[List[Tuple[Token, Dict[str, Token]]]] = []
        for arc in t.consume:
            place_tokens = self._resolve_tokens(arc.place)
            options: List[Tuple[Token, Dict[str, Token]]] = []
            for tok in place_tokens:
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
            if not options:
                return []
            per_arc.append(options)

        results: List[Tuple[List[Token], Dict[str, Token]]] = []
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
            if not ok:
                continue
            if not self._check_condition(t, merged):
                continue
            if not t.guard(MappingProxyType(merged)):
                continue
            results.append((tokens, merged))
        return results

    @staticmethod
    def _eval_condition_term(term: str, binding: Mapping[str, Token], net: PetriNet) -> bool:
        t = term.strip()
        if t.startswith("?!"):
            name = t[2:]
            if "." in name:
                place, role = name.split(".", 1)
                if place in net.places:
                    return not any(role in tok.parts for tok in net.places[place].tokens)
            return name not in binding
        if t.startswith("?"):
            name = t[1:]
            if "." in name:
                place, role = name.split(".", 1)
                if place in net.places:
                    return any(role in tok.parts for tok in net.places[place].tokens)
            return name in binding
        if t.startswith("!"):
            pid = t[1:]
            return len(net.places[pid].tokens) == 0
        if t.startswith("$"):
            parts = t[1:].split(maxsplit=1)
            if len(parts) == 2:
                var_name, resource_id = parts[0].strip(), parts[1].strip()
                tok = binding.get(var_name)
                if tok is not None:
                    return PetriEngine._resource_id_matches(tok, resource_id)
            return False
        return bool(net.places[t].tokens)

    def _check_condition(self, t: Transition, binding: Mapping[str, Token]) -> bool:
        if not t.condition:
            return True
        return any(
            all(self._eval_condition_term(term, binding, self.net) for term in or_term.split(","))
            for or_term in t.condition.split("|")
        )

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

        for arc, tok in zip(t.consume, consumed):
            self._consume_from_place(arc.place, tok)

        inst = TransitionInstance(
            id=uuid.uuid4().hex[:8],
            transition_id=t.id,
            binding=dict(binding),
            consumed=list(consumed),
            started_at=self.clock,
        )
        inst.phase_remaining = self._initial_remaining(t.phases[0])
        self.instances[inst.id] = inst

        self._record_event(Event(
            type="transition_fired",
            t=self.clock,
            payload={
                "instance_id": inst.id,
                "transition_id": t.id,
                "consumed": [self._token_dict(tok, self.clock) for tok in consumed],
                "binding": {k: self._token_dict(v, self.clock) for k, v in binding.items()},
                "phase": t.phases[0].name,
            },
        ))
        if t.total_duration() == 0 and not t.phases[0].manual:
            self._complete(inst)
        return inst

    def _initial_remaining(self, phase: Phase) -> int:
        return -1 if phase.manual else phase.duration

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
            t = self.net.transitions[inst.transition_id]
            phase = t.phases[inst.phase_index]
            # Manual phases (or operator-gated resources) stall on tick.
            if phase.manual or self._is_resource_gated(inst):
                continue
            inst.phase_remaining -= 1
            if inst.phase_remaining > 0:
                continue
            self._advance_or_complete(inst, t)
        return self.clock

    def complete_phase(self, instance_id: str) -> None:
        """Operator-confirms the current phase finished."""
        inst = self.instances[instance_id]
        if inst.state is not InstanceState.RUNNING:
            raise RuntimeError(f"instance '{instance_id}' is not running")
        t = self.net.transitions[inst.transition_id]
        self._advance_or_complete(inst, t)

    def _advance_or_complete(self, inst: TransitionInstance, t: Transition) -> None:
        if inst.phase_index + 1 < len(t.phases):
            inst.phase_index += 1
            inst.phase_remaining = self._initial_remaining(t.phases[inst.phase_index])
            self._record_event(Event(
                type="phase_advanced",
                t=self.clock,
                payload={
                    "instance_id": inst.id,
                    "phase_index": inst.phase_index,
                    "phase": t.phases[inst.phase_index].name,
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
    # Forced completion / failure                                        #
    # ------------------------------------------------------------------ #
    def complete_now(self, instance_id: str) -> None:
        inst = self.instances[instance_id]
        if inst.state is not InstanceState.RUNNING:
            raise RuntimeError(f"instance '{instance_id}' is not running")
        self._complete(inst)

    def fail(self, instance_id: str, reason: str) -> None:
        inst = self.instances[instance_id]
        inst.state = InstanceState.FAILED
        inst.error = reason
        inst.finished_at = self.clock
        # Compensate: return consumed tokens to their original places.
        t = self.net.transitions[inst.transition_id]
        for arc, tok in zip(t.consume, inst.consumed):
            self.net.places[arc.place].add(tok)
        self._record_event(Event(
            type="transition_failed",
            t=self.clock,
            payload={"instance_id": inst.id, "reason": reason},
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
        produced: List[Tuple[str, Token]] = []
        for arc in t.produce:
            if arc.guard is not None and not self._guard_matches(arc.guard, inst.binding):
                continue  # guard predicate not satisfied — skip this arc
            tok = self._materialise(arc, inst.binding).at_age_zero(self.clock)
            self.net.places[arc.place].add(tok)
            produced.append((arc.place, tok))
        inst.state = InstanceState.DONE
        inst.finished_at = self.clock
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
    def _materialise(arc: OutputArc, binding: Mapping[str, Token]) -> Token:
        if isinstance(arc.expr, Ref):
            return PetriEngine._resolve_var(arc.expr.name, binding)
        # Pack: build a composite from bound variables.  Skip roles whose
        # variable is absent (e.g. an optional unpack role was missing).
        # A tuple of variables means "first one that is bound wins" — the
        # pass-through fallback keeps prior content when nothing advanced.
        items: Dict[str, Token] = {}
        for role, var in arc.expr.roles.items():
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

    def snapshot(self) -> Dict[str, Any]:
        pending = self._pending_events
        self._pending_events = []
        return {
            "tick": self.clock,
            "net": self.net.to_dict(),
            "instances": [
                inst.to_dict(self.net.transitions[inst.transition_id], clock=self.clock)
                for inst in self.instances.values()
            ],
            "enabled": self._enabled_snapshot(),
            "event_count": len(self.events),
            "events": pending,
            "manual_resources": sorted(self.manual_resources),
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
