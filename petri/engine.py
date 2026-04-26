"""Engine: enabled-set computation, firing, transition instances, phases."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from itertools import product
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

from .events import Event, EventLog
from .net import PetriNet, Phase, Place, Transition
from .tokens import ResourceToken, Token


# --------------------------------------------------------------------------- #
# Transition instance                                                          #
# --------------------------------------------------------------------------- #

class InstanceState(str, Enum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass
class TransitionInstance:
    """A live execution of a transition.

    Inputs are consumed at fire time; outputs are produced on completion.
    Phases run sequentially; each ticks down `_phase_remaining` per step.
    """
    id: str
    transition_id: str
    consumed: List[Token]
    state: InstanceState = InstanceState.RUNNING
    phase_index: int = 0
    _phase_remaining: int = 0
    context: Dict[str, Any] = field(default_factory=dict)
    started_at: float = 0.0
    finished_at: Optional[float] = None
    error: Optional[str] = None

    def current_phase(self, transition: Transition) -> Phase:
        return transition.phases[self.phase_index]

    def to_dict(self, transition: Optional[Transition] = None) -> Dict[str, Any]:
        d = {
            "id": self.id,
            "transition_id": self.transition_id,
            "state": self.state.value,
            "phase_index": self.phase_index,
            "phase_remaining": self._phase_remaining,
            "context": dict(self.context),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "consumed": [t.to_dict() for t in self.consumed],
        }
        if transition is not None:
            d["phase_name"] = transition.phases[self.phase_index].name
            d["phase_count"] = len(transition.phases)
        return d


# --------------------------------------------------------------------------- #
# Engine                                                                      #
# --------------------------------------------------------------------------- #

class PetriEngine:
    """Holds a net + runtime state. Pure-Python, deterministic given inputs."""

    def __init__(self, net: PetriNet) -> None:
        self.net = net
        self.events = EventLog()
        self.instances: Dict[str, TransitionInstance] = {}
        self.tick: int = 0
        # history[N] = full snapshot AFTER event N has been applied;
        # history[-1] is the snapshot before any events (i.e. initial marking).
        # Captured eagerly so the UI scrubber can rewind cheaply.
        self._history: List[Dict[str, Any]] = [self._capture_history_frame()]

    # ------------------------------------------------------------------- #
    # History capture                                                      #
    # ------------------------------------------------------------------- #
    def _capture_history_frame(self) -> Dict[str, Any]:
        return {
            "tick": self.tick,
            "marking": {
                pid: [tok.to_dict() for tok in p.tokens]
                for pid, p in self.net.places.items()
            },
            "instances": [
                inst.to_dict(self.net.transitions[inst.transition_id])
                for inst in self.instances.values()
            ],
        }

    def _record_event(self, event: Event) -> Event:
        self.events.append(event)
        self._history.append(self._capture_history_frame())
        return event

    def history_frame(self, seq: int) -> Dict[str, Any]:
        """Return the snapshot at event seq (-1 = initial, len(events)-1 = latest)."""
        idx = seq + 1  # history[0] = initial (before any events)
        if idx < 0 or idx >= len(self._history):
            raise IndexError(f"no history frame for seq={seq}")
        return self._history[idx]

    # ------------------------------------------------------------------- #
    # Enabled-set                                                          #
    # ------------------------------------------------------------------- #
    def enabled_bindings(self, t: Transition) -> List[List[Token]]:
        """Return every list of input tokens that could fire `t`."""
        if not t.inputs:
            # Source transitions: enabled iff guard accepts empty binding.
            return [[]] if t.guard([]) else []
        candidate_lists = [self.net.places[pid].tokens for pid in t.inputs]
        if any(not c for c in candidate_lists):
            return []
        bindings: List[List[Token]] = []
        for combo in product(*candidate_lists):
            tokens = list(combo)
            # disallow consuming the same token twice (same place repeated)
            if len({id(tok) for tok in tokens}) != len(tokens):
                continue
            if t.guard(tokens):
                bindings.append(tokens)
        return bindings

    def enabled_transitions(self) -> List[Tuple[Transition, List[List[Token]]]]:
        out: List[Tuple[Transition, List[List[Token]]]] = []
        for t in self.net.transitions.values():
            bs = self.enabled_bindings(t)
            if bs:
                out.append((t, bs))
        return out

    # ------------------------------------------------------------------- #
    # Firing                                                               #
    # ------------------------------------------------------------------- #
    def fire(
        self,
        transition_id: str,
        token_ids: Optional[Sequence[str]] = None,
    ) -> TransitionInstance:
        """Consume input tokens and create a running TransitionInstance.

        If `token_ids` is None, the first enabled binding is used.
        """
        t = self.net.transitions[transition_id]
        bindings = self.enabled_bindings(t)
        if not bindings:
            raise RuntimeError(f"transition '{transition_id}' is not enabled")

        binding = bindings[0]
        if token_ids is not None:
            wanted = list(token_ids)
            for b in bindings:
                if [tok.id for tok in b] == wanted:
                    binding = b
                    break
            else:
                raise RuntimeError(
                    f"requested binding {wanted} is not enabled for '{transition_id}'"
                )

        # consume
        for pid, tok in zip(t.inputs, binding):
            self.net.places[pid].remove(tok)

        inst = TransitionInstance(
            id=uuid.uuid4().hex[:8],
            transition_id=t.id,
            consumed=list(binding),
            started_at=self.tick,
        )
        inst._phase_remaining = t.phases[0].duration
        # Pre-bind any resource ids into context for actions to use.
        for tok in binding:
            if isinstance(tok, ResourceToken):
                inst.context.setdefault(f"{tok.resource_type}_id", tok.resource_id)
        self.instances[inst.id] = inst

        self._record_event(Event(
            type="transition_fired",
            t=self.tick,
            payload={
                "instance_id": inst.id,
                "transition_id": t.id,
                "consumed": [tok.to_dict() for tok in binding],
                "phase": t.phases[0].name,
            },
        ))
        # Instant transitions complete immediately.
        if t.total_duration() == 0:
            self._complete(inst)
        return inst

    # ------------------------------------------------------------------- #
    # Phase advancement                                                    #
    # ------------------------------------------------------------------- #
    def step(self) -> int:
        """Advance one engine tick; progress every running instance.

        Returns the new tick count.
        """
        self.tick += 1
        for inst in list(self.instances.values()):
            if inst.state is not InstanceState.RUNNING:
                continue
            t = self.net.transitions[inst.transition_id]
            inst._phase_remaining -= 1
            if inst._phase_remaining > 0:
                continue
            # phase finished
            if inst.phase_index + 1 < len(t.phases):
                inst.phase_index += 1
                inst._phase_remaining = t.phases[inst.phase_index].duration
                self._record_event(Event(
                    type="phase_advanced",
                    t=self.tick,
                    payload={
                        "instance_id": inst.id,
                        "phase_index": inst.phase_index,
                        "phase": t.phases[inst.phase_index].name,
                    },
                ))
            else:
                self._complete(inst)
        return self.tick

    def complete_now(self, instance_id: str) -> None:
        """Force a running instance to complete immediately (manual control)."""
        inst = self.instances[instance_id]
        if inst.state is not InstanceState.RUNNING:
            raise RuntimeError(f"instance '{instance_id}' is not running")
        self._complete(inst)

    def fail(self, instance_id: str, reason: str) -> None:
        inst = self.instances[instance_id]
        inst.state = InstanceState.FAILED
        inst.error = reason
        inst.finished_at = self.tick
        # Return consumed tokens to their input places (compensation).
        t = self.net.transitions[inst.transition_id]
        for pid, tok in zip(t.inputs, inst.consumed):
            self.net.places[pid].add(tok)
        self._record_event(Event(
            type="transition_failed",
            t=self.tick,
            payload={"instance_id": inst.id, "reason": reason},
        ))

    # ------------------------------------------------------------------- #
    # Internal                                                             #
    # ------------------------------------------------------------------- #
    def _complete(self, inst: TransitionInstance) -> None:
        t = self.net.transitions[inst.transition_id]
        produced = self._build_outputs(t, inst)
        for pid, tok in produced:
            self.net.places[pid].add(tok)
        inst.state = InstanceState.DONE
        inst.finished_at = self.tick
        self._record_event(Event(
            type="transition_completed",
            t=self.tick,
            payload={
                "instance_id": inst.id,
                "transition_id": t.id,
                "produced": [{"place": pid, "token": tok.to_dict()} for pid, tok in produced],
            },
        ))

    def _build_outputs(
        self,
        t: Transition,
        inst: TransitionInstance,
    ) -> List[Tuple[str, Token]]:
        if t.output_builder is not None:
            return list(t.output_builder(inst.consumed, inst))
        # Default behavior:
        #   - resource tokens recycle to their original input place
        #     (i.e. robot_free → consume → robot_free again)
        #   - non-resource tokens flow to each declared output place
        out: List[Tuple[str, Token]] = []
        non_resource = [tok for tok in inst.consumed if not isinstance(tok, ResourceToken)]
        for pid, tok in zip(t.inputs, inst.consumed):
            if isinstance(tok, ResourceToken):
                out.append((pid, tok))
        for pid in t.outputs:
            if non_resource:
                out.append((pid, non_resource[0]))
            else:
                out.append((pid, Token(kind="part")))
        return out

    # ------------------------------------------------------------------- #
    # Snapshot for UI                                                      #
    # ------------------------------------------------------------------- #
    def snapshot(self) -> Dict[str, Any]:
        enabled = []
        for t, bindings in self.enabled_transitions():
            enabled.append({
                "transition_id": t.id,
                "bindings": [[tok.to_dict() for tok in b] for b in bindings],
            })
        return {
            "tick": self.tick,
            "net": self.net.to_dict(),
            "instances": [
                inst.to_dict(self.net.transitions[inst.transition_id])
                for inst in self.instances.values()
            ],
            "enabled": enabled,
            "event_count": len(self.events),
        }
