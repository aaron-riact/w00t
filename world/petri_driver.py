from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from petri.engine import PetriEngine
from petri.net import DeviceCommand, Phase, Transition
from petri.scheduler import Choice, FirstAvailable, Scheduler
from petri.scenarios import load_scenario
from petri.tokens import Token
from world import MoveTo, World, step
from world.executor import (
    CompoundAction, Extract, ExtractOutput, FetchVise, LoadRaw, LoadSemi,
    Output, Process, Shuttle, plan,
)

TRANSITION_CMD: Dict[str, Callable[[World, Dict[str, Token]], CompoundAction]] = {
    "unload_V1": lambda w, b: FetchVise(vise_id="vA"),
    "unload_V2": lambda w, b: FetchVise(vise_id="vB"),
    "pick":       lambda w, b: LoadRaw(),
    "load":       lambda w, b: Shuttle(),
    "load_V1":    lambda w, b: Shuttle(),
    "load_V2":    lambda w, b: Shuttle(),
    "do_machine": lambda w, b: Process(),
    "pick_part": lambda w, b: Extract(),
    "place_held":  lambda w, b: LoadSemi(),
    "place_done": lambda w, b: ExtractOutput(),
}

# Transitions that issue a device command when a device registry is
# provisioned (device_id, command_name, args). Without a registry the
# fallback above (world-model primitives) runs instead.
TRANSITION_COMMAND: Dict[str, Tuple[str, str, Dict[str, Any]]] = {
    "do_machine": ("machine", "run", {}),
}


class PhaseResolver(ABC):
    @abstractmethod
    def get_phases(
        self, t: Transition, w: World, binding: Dict[str, Token]
    ) -> List[Phase]:
        ...


class NoopResolver(PhaseResolver):
    def get_phases(self, t, w, binding):
        return t.phases


class ExecutorResolver(PhaseResolver):
    """Resolves phases from world-model actions, or device commands when a
    device registry is provisioned (see TRANSITION_COMMAND)."""

    def __init__(self, registry=None) -> None:
        self.registry = registry

    def get_phases(self, t, w, binding):
        spec = TRANSITION_COMMAND.get(t.id)
        if spec is not None and self.registry is not None:
            device_id, name, args = spec
            duration = t.phases[0].duration if t.phases else 1
            return [Phase(
                f"{device_id}.{name}", duration=duration,
                command=DeviceCommand(device_id, name, args),
            )]
        builder = TRANSITION_CMD.get(t.id)
        if builder is None:
            return t.phases
        prims = plan(w, builder(w, binding))
        return [Phase(type(p).__name__, 1, primitives=(p,)) for p in prims]


class PetriWorldDriver:
    def __init__(
        self,
        net,
        world: World,
        resolver: Optional[PhaseResolver] = None,
        scheduler: Optional[Scheduler] = None,
    ) -> None:
        self.net = net
        self.world = world
        self.engine = PetriEngine(net)
        self.resolver = resolver or ExecutorResolver()
        self.scheduler = scheduler or FirstAvailable()

    def step(self) -> Optional[str]:
        # Prune done instances so their stale phase_index doesn't trip
        # history capture inside the upcoming fire().
        done = [iid for iid, i in self.engine.instances.items()
                if i.state != "running"]
        for iid in done:
            del self.engine.instances[iid]

        enabled = self.engine.enabled_transitions()
        choice: Optional[Choice] = self.scheduler.choose(enabled)
        if choice is None:
            self.engine.tick()
            return None

        t, consumed = choice
        binding = self._binding(t, consumed)
        phases = self.resolver.get_phases(t, self.world, binding)

        # TODO: mutating t.phases couples driver to engine internals,
        # but is safe here (pruned done instances, single-threaded,
        # robot_free capacity-1). Cleaner options: pass phases_override
        # through engine.fire() or track phases externally.
        orig = t.phases
        t.phases = phases
        inst = self.engine.fire(t.id, [tok.id for tok in consumed])

        while inst.state == "running":
            idx = inst.phase_index
            for prim in phases[idx].primitives:
                self._exec_prim(prim)
            self.engine.tick()

        t.phases = orig
        return t.id

    def _binding(
        self, t: Transition, consumed: List[Token]
    ) -> Dict[str, Token]:
        b: Dict[str, Token] = {}
        for arc, tok in zip(t.consume, consumed):
            b[arc.bind] = tok
            if arc.unpack:
                for role, var in arc.unpack.items():
                    if role in tok.parts:
                        b[var] = tok.parts[role]
        return b

    def _exec_prim(self, prim: Any) -> None:
        if isinstance(prim, MoveTo) and self.world.arm.position == prim.target:
            return
        step(self.world, prim)
