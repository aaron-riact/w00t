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

The best rhythm is then the cycle of steps delivering the most parts per
tick — a maximum mean cycle — found with Howard's policy iteration. Its
result is also a best step from every state: the gain (parts per tick the
cell can sustain from there) and, among steps of equal gain, the one that
gets there soonest (the bias).

A batch is finite: its best schedule is not a steady cycle but the fastest
way to finish the parts left. `finish_ticks(state, c)` is that time, exact,
from one table per count of parts left in the source — built from the empty
source up, picking a part stepping down a table. Followed from the start, it
gives a batch's schedule: a lead-in, a loop repeating exactly, a lead-out.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
import heapq
from typing import Dict, Hashable, List, Optional, Set, Tuple
import uuid

from .engine import InstanceState, PetriEngine, TransitionInstance
from .net import Phase
from .safety import Key, Marking, SafeSet, _parts, _shape
from .scheduler import EnabledEntry
from .scenarios import load_scenario
from .tokens import Token

Action = Optional[Tuple[str, Tuple[Hashable, ...]]]  # (transition, consumed shapes); None = wait
TimedKey = Tuple[Key, Tuple[Hashable, ...]]
Step = Tuple[Action, TimedKey, int]                  # (action, next state, parts delivered)

# Up to this many parts left in the source, the pump follows the exact
# fastest finish; beyond it, the steady rhythm, which the finish converges
# to anyway — and whose tables do not grow with the batch.
BATCH_HORIZON = 50


def _howard(steps: Dict[TimedKey, List[Step]]) -> Tuple[
        Dict[TimedKey, Fraction], Dict[TimedKey, Fraction], Dict[TimedKey, int]]:
    """Howard's policy iteration for the maximum mean cycle, every step one
    tick long and worth the parts it delivers. Exact: gains are fractions.

    Returns per state its gain, its bias, and the index of a best step.
    Improves the gain first, then — among steps of equal gain — the bias,
    and changes a state's step only when strictly better, so it ends."""
    policy = {v: max(range(len(s)), key=lambda i: s[i][2]) for v, s in steps.items()}
    while True:
        gain, bias = _evaluate(steps, policy)
        changed = False
        for v, s in steps.items():
            best = max(range(len(s)), key=lambda i: gain[s[i][1]])
            if gain[s[best][1]] > gain[v]:
                policy[v], changed = best, True
        if changed:
            continue
        for v, s in steps.items():
            value = lambda i: s[i][2] - gain[v] + bias[s[i][1]]
            best = max((i for i in range(len(s)) if gain[s[i][1]] == gain[v]), key=value)
            if value(best) > bias[v]:
                policy[v], changed = best, True
        if not changed:
            return gain, bias, policy


def _evaluate(steps: Dict[TimedKey, List[Step]], policy: Dict[TimedKey, int]) -> Tuple[
        Dict[TimedKey, Fraction], Dict[TimedKey, Fraction]]:
    """Gain and bias of a policy: each state follows its one chosen step, so
    the policy graph is a set of cycles with trees running into them."""
    succ = {v: steps[v][policy[v]] for v in steps}
    gain: Dict[TimedKey, Fraction] = {}
    bias: Dict[TimedKey, Fraction] = {}
    state: Dict[TimedKey, int] = {}          # 1 = on the current walk, 2 = done
    for root in steps:
        walk = []
        v = root
        while v not in state:
            state[v] = 1
            walk.append(v)
            v = succ[v][1]
        if state[v] == 1:                    # closed a new cycle at v
            loop = walk[walk.index(v):]
            g = Fraction(sum(succ[u][2] for u in loop), len(loop))
            gain[v], bias[v] = g, Fraction(0)
            for u in reversed(loop[1:]):
                w = succ[u][1]
                gain[u], bias[u] = g, succ[u][2] - g + bias[w]
            for u in loop:
                state[u] = 2
            walk = walk[:walk.index(v)]
        for u in reversed(walk):             # trees run into what is known
            w = succ[u][1]
            gain[u], bias[u] = gain[w], succ[u][2] - gain[w] + bias[w]
            state[u] = 2
    return gain, bias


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
            tid: replace(t, static_phases=(Phase("run", safe.ticks[tid]),))
            for tid, t in net.transitions.items()
        })
        # One scratch engine, cleared and refilled for every state tried: the
        # net never changes, so neither need its validated conditions.
        self._engine = PetriEngine(self._net, history=False)
        self._engine.set_goal_override(True)
        start: TimedState = ({pid: list(p.tokens) for pid, p in net.places.items()}, ())
        self.start = self.key(start)
        # _examples: one concrete timed state per key, to draw or reload it.
        self.steps, self._examples = self._explore(start)
        # gain: parts per tick sustainable from each state; bias: how much
        # sooner than a steady rhythm it gets there; policy: a best step.
        self.gain, self.bias, self.policy = _howard(self.steps)
        self.best = self.gain[self.start]
        # For batches: which moves take a part from the supply, the steps that
        # do and do not, reversed for the search, and the tables built so far.
        self._takes_supply = {tid for tid, t in self._net.transitions.items()
                              if any(arc.place == safe.source for arc in t.consume)}
        self._stay_preds: Dict[TimedKey, List[TimedKey]] = {}
        self._pick_succs: Dict[TimedKey, List[TimedKey]] = {}
        for k, steps in self.steps.items():
            for action, k2, _ in steps:
                if self._picks(action):
                    self._pick_succs.setdefault(k, []).append(k2)
                else:
                    self._stay_preds.setdefault(k2, []).append(k)
        self._finish: List[Dict[TimedKey, int]] = []

    # ------------------------------------------------------------------ #
    # Runtime                                                             #
    # ------------------------------------------------------------------ #
    def live_key(self, engine: PetriEngine) -> TimedKey:
        """Where a live engine stands in the timed state space."""
        marking = {pid: list(p.tokens) for pid, p in engine.net.places.items()}
        running = tuple(
            Running(i.transition_id, tuple(i.binding.items()), (), (), self._remaining(i))
            for i in engine.instances.values() if i.state is InstanceState.RUNNING
        )
        return self.key((marking, running))

    def _remaining(self, inst: TransitionInstance) -> int:
        """Ticks left for a live instance: what is left of its current phase,
        then every later phase in full. A timed phase counts down; a device
        command's elapsed time is not known here, so its phase counts in full."""
        durations = self.safe.durations or {}

        def full(p: Phase) -> int:
            if p.command is None:
                return p.duration
            return durations[f"{p.command.device_id}.{p.command.name}"]

        now = inst.phases[inst.phase_index]
        left = (inst.phase_remaining if now.command is None and inst.phase_remaining >= 0
                else full(now))
        return left + sum(full(p) for p in inst.phases[inst.phase_index + 1:])

    def best_moves(self, engine: PetriEngine,
                   allowed: List[EnabledEntry]) -> Optional[List[EnabledEntry]]:
        """Of the allowed moves, those a best policy takes from where the cell
        stands; [] when waiting is best. None when the plan does not apply:

        * supply has run out — the rhythm is a steady state for endless
          supply, and following it now fetches parts that do not exist, each
          fetch undone by whatever drains the cell, forever;
        * the cell stands somewhere the search never reached;
        * no best move is possible right now.
        """
        if not engine.net.places[self.safe.source].tokens:
            return None
        k = self.live_key(engine)
        if k not in self.steps:
            return None
        g, b = self.gain[k], self.bias[k]
        best = {a for a, k2, r in self.steps[k]
                if self.gain[k2] == g and r - g + self.bias[k2] == b}
        if None in best:
            return []      # waiting is as good as any move: make none
        out = []
        for t, bindings in allowed:
            kept = [(c, x) for c, x in bindings
                    if (t.id, tuple(_shape(tok) for tok in c)) in best]
            if kept:
                out.append((t, kept))
        return out or None

    # ------------------------------------------------------------------ #
    # Batches: the fastest way to finish the parts left                  #
    # ------------------------------------------------------------------ #
    def _picks(self, action: Action) -> bool:
        return action is not None and action[0] in self._takes_supply

    @staticmethod
    def _finished(key: TimedKey) -> bool:
        """Nothing running and no part left in the cell."""
        return not key[1] and not any(_parts(t) for _, toks in key[0] for t in toks)

    def _table(self, left: int) -> Dict[TimedKey, int]:
        """Fewest ticks to finish from each state with `left` parts still in
        the source. Built from the empty source up, each table from the one
        below: a pick steps down a table, any other step stays."""
        while len(self._finish) <= left:
            below = self._finish[-1] if self._finish else None
            heap = []
            for i, k in enumerate(self.steps):
                seed = 0 if below is None and self._finished(k) else None
                if below is not None:
                    down = [1 + below[w] for w in self._pick_succs.get(k, ()) if w in below]
                    seed = min(down, default=None)
                if seed is not None:
                    heap.append((seed, i, k))
            heapq.heapify(heap)
            table: Dict[TimedKey, int] = {}
            order = {k: i for i, k in enumerate(self.steps)}
            while heap:
                d, _, k = heapq.heappop(heap)
                if k in table:
                    continue
                table[k] = d
                for u in self._stay_preds.get(k, ()):
                    if u not in table:
                        heapq.heappush(heap, (d + 1, order[u], u))
            self._finish.append(table)
        return self._finish[left]

    def finish_ticks(self, key: TimedKey, left: int) -> Optional[int]:
        """Fewest ticks from `key` until every part — those in the cell and the
        `left` still in the source — is delivered; None if it cannot be done."""
        return self._table(left).get(key)

    def _finishing_steps(self, key: TimedKey, left: int) -> Set[Action]:
        """The steps from `key` on a fastest finish."""
        d = self.finish_ticks(key, left)
        if d is None:
            return set()
        best = set()
        for action, k2, _ in self.steps[key]:
            if self._picks(action):
                if left and self._table(left - 1).get(k2) == d - 1:
                    best.add(action)
            elif self._table(left).get(k2) == d - 1:
                best.add(action)
        return best

    def batch_moves(self, engine: PetriEngine,
                    allowed: List[EnabledEntry]) -> Optional[List[EnabledEntry]]:
        """Of the allowed moves, those on a fastest finish of the batch — the
        parts in the cell and those left in the source; [] when waiting is as
        fast. None when the cell stands somewhere the search never reached,
        or no fastest move is possible right now."""
        left = len(engine.net.places[self.safe.source].tokens)
        best = self._finishing_steps(self.live_key(engine), left)
        if not best:
            return None
        if None in best:
            return []
        out = []
        for t, bindings in allowed:
            kept = [(c, x) for c, x in bindings
                    if (t.id, tuple(_shape(tok) for tok in c)) in best]
            if kept:
                out.append((t, kept))
        return out or None

    def batch(self, parts: int) -> List[Tuple[TimedKey, Step]]:
        """The fastest schedule for a batch of `parts` from the start: each
        tick's state and the step taken — waiting when that is as fast."""
        path: List[Tuple[TimedKey, Step]] = []
        k, left = self.start, parts
        while not (left == 0 and self._finished(k)):
            best = self._finishing_steps(k, left)
            if not best:
                raise ValueError(f"a batch of {parts} cannot be finished from here")
            step = next(s for s in self.steps[k]
                        if s[0] == (None if None in best else min(a for a in best if a)))
            path.append((k, step))
            left -= self._picks(step[0])
            k = step[1]
        return path

    def batch_sections(self, parts: int) -> List[Tuple[str, List[Tuple[int, TimedKey, Step]], int]]:
        """A batch's schedule as (name, [(tick, state, step)…], repeats):
        the lead-in, the loop — the longest stretch whose states repeat
        exactly, shown once with how often it runs — and the lead-out. A
        batch too short to repeat anything is one section, the whole batch."""
        path = self.batch(parts)
        ids: Dict[TimedKey, int] = {}
        seq = [ids.setdefault(k, len(ids)) for k, _ in path]   # states as ints
        seen: Dict[int, int] = {}
        recurs = [None] * len(seq)                              # next tick in the same state
        for t in range(len(seq) - 1, -1, -1):
            recurs[t] = seen.get(seq[t])
            seen[seq[t]] = t
        best = (0, 0, 1)                                        # (start, period, repeats)
        for i, j in enumerate(recurs):
            if j is None:
                continue
            p, r = j - i, 1
            while seq[i + r * p: i + (r + 1) * p] == seq[i: i + p]:
                r += 1
            if r >= 2 and r * p > best[1] * best[2]:
                best = (i, p, r)
        i, p, r = best
        ticked = [(t, k, step) for t, (k, step) in enumerate(path)]
        if r < 2:
            return [("whole batch", ticked, 1)]
        return [("lead-in", ticked[:i], 1),
                ("loop", ticked[i:i + p], r),
                ("lead-out", ticked[i + r * p:], 1)]

    def cycle(self) -> Tuple[List[Step], List[Step]]:
        """The best policy followed from the start: the steps that lead in,
        then the steps of the cycle it settles into — the cell's rhythm."""
        lead_in, loop, _ = self._walk()
        return lead_in, loop

    def _walk(self) -> Tuple[List[Step], List[Step], TimedKey]:
        """cycle(), plus the state the cycle starts from."""
        seen: Dict[TimedKey, int] = {}
        path: List[Step] = []
        k = self.start
        while k not in seen:
            seen[k] = len(path)
            step = self.steps[k][self.policy[k]]
            path.append(step)
            k = step[1]
        return path[:seen[k]], path[seen[k]:], k

    def batch_summary(self, parts: int) -> Dict[str, object]:
        """A batch's fastest schedule as data: its sections — lead-in, loop
        with its repeats, lead-out — each move with a frame of the cell as it
        stands at that tick."""
        sections = []
        for name, steps, repeats in self.batch_sections(parts):
            rows = []
            for tick, k, (action, _, delivered) in steps:
                if action is None and not delivered:
                    continue
                what = self._net.transitions[action[0]].label if action else "part delivered"
                frame = self.frame(k)
                frame["description"] = f"tick {tick}: {what} — {frame['description']}"
                rows.append({"tick": tick, "move": action[0] if action else None,
                             "delivered": delivered, "example": frame})
            sections.append({"name": name, "repeats": repeats, "ticks": len(steps), "steps": rows})
        return {"parts": parts, "ticks": self.finish_ticks(self.start, parts), "sections": sections}

    def batch_report(self, parts: int) -> str:
        lines = [f"a batch of {parts}: {self.finish_ticks(self.start, parts)} ticks, "
                 f"the fastest finish"]
        for name, steps, repeats in self.batch_sections(parts):
            lines.append(f"  {name}: {len(steps)} ticks" + (f" x {repeats}" if repeats > 1 else ""))
            for tick, _, (action, _, delivered) in steps:
                if action is not None:
                    lines.append(f"    +{tick:<4} {action[0]}")
                if delivered:
                    lines.append(f"    +{tick:<4} {'part' if delivered == 1 else f'{delivered} parts'} delivered")
        return "\n".join(lines)

    def summary(self) -> Dict[str, object]:
        """The rhythm as data: its rate, and each move of one cycle with a
        frame of the cell as it stands at that tick — running instances too."""
        lead_in, loop, k = self._walk()
        cycle = []
        for tick, (action, after, delivered) in enumerate(loop):
            if action is not None or delivered:
                what = self._net.transitions[action[0]].label if action else "part delivered"
                frame = self.frame(k)
                frame["description"] = f"+{tick} of {len(loop)}: {what} — {frame['description']}"
                cycle.append({"tick": tick, "move": action[0] if action else None,
                              "delivered": delivered, "example": frame})
            k = after
        return {"parts": sum(d for _, _, d in loop), "ticks": len(loop),
                "lead_in": len(lead_in), "cycle": cycle}

    def frame(self, key: TimedKey) -> Dict[str, object]:
        """A timed state shaped like a history frame — its running instances
        included, so the canvas shows what is under way at that tick."""
        snap = self._load(self._examples[key]).snapshot()
        marking = {p["id"]: [{**t, "age": 0} for t in p["tokens"]]
                   for p in snap["net"]["places"]}
        marking.update(snap["merge_marking"])
        return {"tick": 0, "marking": marking, "enabled": snap["enabled"],
                "instances": snap["instances"], "blocked": {},
                "description": self.safe.describe(key[0])}

    def report(self) -> str:
        lead_in, loop = self.cycle()
        parts = sum(d for _, _, d in loop)
        lines = [f"best steady state: {parts} part{'s' if parts != 1 else ''} every "
                 f"{len(loop)} ticks ({float(self.best) * 100:.1f} per 100 ticks), "
                 f"after {len(lead_in)} ticks of lead-in",
                 "the rhythm, one cycle:"]
        tick = 0
        for action, _, delivered in loop:
            if action is not None:
                lines.append(f"  +{tick:<3} {action[0]}")
            if delivered:
                lines.append(f"  +{tick:<3} {'part' if delivered == 1 else f'{delivered} parts'} delivered")
            tick += 1
        return "\n".join(lines)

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
        engine = self._engine
        engine.instances.clear()
        engine.drain_events()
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

    def _projected(self, engine: PetriEngine) -> Marking:
        marking = {pid: list(p.tokens) for pid, p in self._net.places.items()}
        for pid, tok in engine.pending_outputs():
            marking[pid].append(tok)
        return marking

    def _projected_key(self, engine: PetriEngine) -> Key:
        return self.safe.key(self._projected(engine))

    # ------------------------------------------------------------------ #
    # Exploration                                                         #
    # ------------------------------------------------------------------ #
    def _successors(self, state: TimedState) -> List[Tuple[Action, TimedState, int]]:
        """Every step from *state*: wait, or fire one allowed move; then tick."""
        marking, running = state
        # Supply never runs dry: one fresh raw part, the same for every step
        # tried from this state so token ids stay stable across reloads.
        raw = self.safe.supply()
        state = ({**marking, self.safe.source: [raw]}, running)
        engine = self._load(state)
        # Moves a never_fire rule bans here — judged, like every rule, on the
        # state once what is running has landed.
        banned = self.safe.banned_in(self._projected(engine))
        choices: Dict[Action, List[str]] = {None: []}
        for t, bindings in engine.enabled_transitions():
            if t.id in banned:
                continue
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
            delivered = sum(len(self._net.places[s].tokens) for s in self.safe.delivers)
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
