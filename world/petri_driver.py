from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from petri.engine import PetriEngine
from petri.net import DeviceCommand, Phase, Transition
from petri.scheduler import Choice, FirstAvailable, Scheduler
from petri.scenarios import load_scenario
from petri.tokens import Token
from world import (
    MoveTo, PickPart, PickSource, PlaceOutput, PlacePart, Process,
    World, step,
)
from world.executor import (
    CompoundAction, Extract, ExtractOutput, FetchVise, LoadRaw, LoadSemi,
    Output, Process, Shuttle, _gripper_prims, plan,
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

def _command_spec(p):
    """Project one world-model action to a device command, or None when it
    has no device equivalent (that transition stays primitive)."""
    if isinstance(p, MoveTo):
        return "arm", "moveL", {"target": p.target.name.lower()}
    if isinstance(p, Process):
        return "machine", "run", {}
    if isinstance(p, (PickPart, PickSource)):
        return f"gripper{p.gripper}", "grasp", {"action": "grip"}
    if isinstance(p, (PlacePart, PlaceOutput)):
        return f"gripper{p.gripper}", "grasp", {"action": "release"}
    return None


def _project_commands(prims, duration):
    """Map a world-model plan to device command phases, or None when a step
    has no device projection (that transition stays primitive)."""
    phases = []
    for p in prims:
        spec = _command_spec(p)
        if spec is None:
            return None
        device_id, name, args = spec
        phases.append(Phase(
            f"{device_id}.{name}", duration=duration,
            command=DeviceCommand(device_id, name, args),
        ))
    return phases


class PhaseResolver(ABC):
    @abstractmethod
    def get_phases(
        self, t: Transition, w: World, binding: Dict[str, Token]
    ) -> List[Phase]:
        ...


class NoopResolver(PhaseResolver):
    def get_phases(self, t, w, binding):
        return list(t.static_phases)


class ExecutorResolver(PhaseResolver):
    """Resolves phases from world-model actions, or from device commands
    when a device registry is provisioned.

    The world-model plan stays the single source of truth (it picks the
    free gripper and orders the moves). With a registry, each plan step is
    projected to a device command phase; steps without a device equivalent
    (vise moves) keep the whole transition on primitives."""

    def __init__(self, registry=None) -> None:
        self.registry = registry

    def get_phases(self, t, w, binding):
        builder = TRANSITION_CMD.get(t.id)
        if builder is None:
            return list(t.static_phases)
        prims = plan(w, builder(w, binding))
        if self.registry is not None:
            duration = t.static_phases[0].duration if t.static_phases else 1
            projected = _project_commands(prims, duration)
            if projected is not None:
                return projected
        return [Phase(type(p).__name__, 1, primitives=(p,)) for p in prims]

    def phases_for(self, t_id: str, duration: int):
        """World-free shape of the phases transition `t_id` will run: canonical
        gripper 1, device-command projection when a registry is provisioned,
        else primitive names. Returns None for transitions not mapped here
        (they run their declared phases). The shape never depends on world
        state, so a pre-fire preview cannot flicker."""
        builder = TRANSITION_CMD.get(t_id)
        if builder is None:
            return None
        prims = _gripper_prims(builder(None, {}), 1)
        if self.registry is not None:
            projected = _project_commands(prims, duration)
            if projected is not None:
                return projected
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
        inst = self.engine.fire(
            t.id, [tok.id for tok in consumed], phases=phases,
        )

        while inst.state == "running":
            idx = inst.phase_index
            for prim in phases[idx].primitives:
                self._exec_prim(prim)
            self.engine.tick()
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
