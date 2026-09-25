"""The cell's best rhythm — throughput from declared durations. Prototype.

The safe set (`petri.safety`) knows which moves keep the cell able to
produce, but not how long anything takes, so it cannot tell a cell that
machines while the robot fetches the next part from one that waits. This
module adds time.

A timed state is the marking plus what is running, each running instance
with its ticks left. A step is what one pump iteration does: fire at most
one move — or none, and wait — then tick once. Every step therefore takes
exactly one tick, and its reward is the parts delivered during it.

The steps run on a scratch copy of the net in which each transition has a
single timed phase as long as the workflow says it takes, and running
instances are real engine instances — so capacity promises, conditions and
completions are the engine's own, not a second rendering of them. Only
moves the safe set allows are taken, judged on the state once everything
running has landed, as the runtime filter judges them.

Part identity, supply and delivered parts are forgotten as in the safe set.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Dict, Hashable, List, Optional, Tuple
import uuid

from .engine import InstanceState, PetriEngine, TransitionInstance
from .net import Phase
from .safety import Key, Marking, SafeSet, _shape
from .scenarios import load_scenario
from .tokens import Token

Action = Optional[Tuple[str, Tuple[Hashable, ...]]]  # (transition, consumed shapes); None = wait
TimedKey = Tuple[Key, Tuple[Hashable, ...]]
Step = Tuple[Action, TimedKey, int]                  # (action, next state, parts delivered)


@dataclass(frozen=True)
class Running:
    """A running instance, concretely: enough to put it back in an engine."""
    transition_id: str
    binding: Tuple[Tuple[str, Token], ...]
    consumed: Tuple[Token, ...]
    consumed_from: Tuple[str, ...]
    remaining: int


TimedState = Tuple[Marking, Tuple[Running, ...]]


class Rhythm:
    """The timed state space of a workflow's net, explored once."""

    def __init__(self, safe: SafeSet) -> None:
        if safe.ticks is None:
            raise ValueError(f"{safe.scenario}: the workflow declares no durations")
        self.safe = safe
        net = load_scenario(safe.path)
        self._net = replace(net, transitions={
            tid: replace(t, static_phases=(Phase("timed", safe.ticks[tid]),))
            for tid, t in net.transitions.items()
        })
        start: TimedState = ({pid: list(p.tokens) for pid, p in net.places.items()}, ())
        self.start = self.key(start)
        # _examples: one concrete timed state per key, to draw or reload it.
        self.steps, self._examples = self._explore(start)

    # ------------------------------------------------------------------ #
    # Timed state                                                         #
    # ------------------------------------------------------------------ #
    def key(self, state: TimedState) -> TimedKey:
        marking, running = state
        return self.safe.key(marking), tuple(sorted(
            (r.transition_id, r.remaining, tuple(sorted((v, _shape(t)) for v, t in r.binding)))
            for r in running
        ))

    def _load(self, state: TimedState) -> PetriEngine:
        """An engine standing in *state*: its marking, and its running
        instances restored with their ticks left."""
        marking, running = state
        for pid, place in self._net.places.items():
            for tok in list(place.tokens):
                place.remove(tok)
            if pid not in self.safe.sinks:
                for tok in marking.get(pid, ()):
                    place.add(tok)
        engine = PetriEngine(self._net, history=False)
        engine.set_goal_override(True)
        for r in running:
            inst = TransitionInstance(
                id=uuid.uuid4().hex[:8], transition_id=r.transition_id,
                binding=dict(r.binding), consumed=list(r.consumed),
                consumed_from=list(r.consumed_from),
                phases=self._net.transitions[r.transition_id].static_phases,
                phase_remaining=r.remaining,
            )
            engine.instances[inst.id] = inst
        return engine

    def _capture(self, engine: PetriEngine) -> TimedState:
        marking = {pid: list(p.tokens) for pid, p in self._net.places.items()}
        running = tuple(
            Running(i.transition_id, tuple(i.binding.items()), tuple(i.consumed),
                    tuple(i.consumed_from), i.phase_remaining)
            for i in engine.instances.values() if i.state is InstanceState.RUNNING
        )
        return marking, running

    def _projected_key(self, engine: PetriEngine) -> Key:
        marking = {pid: list(p.tokens) for pid, p in self._net.places.items()}
        for pid, tok in engine.pending_outputs():
            marking[pid].append(tok)
        return self.safe.key(marking)

    # ------------------------------------------------------------------ #
    # Exploration                                                         #
    # ------------------------------------------------------------------ #
    def _successors(self, state: TimedState) -> List[Tuple[Action, TimedState, int]]:
        """Every step from *state*: wait, or fire one allowed move; then tick."""
        marking, running = state
        # Supply never runs dry: one fresh raw part, the same for every step
        # tried from this state so token ids stay stable across reloads.
        raw = Token(kind=self.safe.raw.kind, data=self.safe.raw.data)
        state = ({**marking, self.safe.source: [raw]}, running)
        engine = self._load(state)
        choices: Dict[Action, List[str]] = {None: []}
        for t, bindings in engine.enabled_transitions():
            for consumed, _ in bindings:
                action = (t.id, tuple(_shape(tok) for tok in consumed))
                choices.setdefault(action, [tok.id for tok in consumed])
        out = []
        for action, token_ids in choices.items():
            engine = self._load(state)
            if action is not None:
                engine.fire(action[0], token_ids)
                if self._projected_key(engine) not in self.safe.safe:
                    continue          # the filter would refuse it at runtime
            engine.tick()
            delivered = sum(len(self._net.places[s].tokens) for s in self.safe.sinks)
            out.append((action, self._capture(engine), delivered))
        return out

    def projected(self, key: TimedKey) -> Key:
        """The state *key* comes to once everything running has landed."""
        return self._projected_key(self._load(self._examples[key]))

    def _explore(self, start: TimedState) -> Tuple[
            Dict[TimedKey, List[Step]], Dict[TimedKey, TimedState]]:
        steps: Dict[TimedKey, List[Step]] = {}
        example = {self.key(start): start}
        frontier = [self.key(start)]
        while frontier:
            k = frontier.pop()
            if k in steps:
                continue
            steps[k] = []
            for action, after, delivered in self._successors(example[k]):
                k2 = self.key(after)
                steps[k].append((action, k2, delivered))
                if k2 not in example:
                    example[k2] = after
                    frontier.append(k2)
        return steps, example
