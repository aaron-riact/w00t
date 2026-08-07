from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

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
    Output, Shuttle, gripper_prims, plan,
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

def binding_for(t: Transition, consumed: List[Token]) -> Dict[str, Token]:
    """Re-derive a transition's variable binding from the tokens it consumed.

    Shared by both drivers so they cannot disagree about what a transition's
    variables are bound to.
    """
    b: Dict[str, Token] = {}
    for arc, tok in zip(t.consume, consumed):
        b[arc.bind] = tok
        if arc.unpack:
            for role, var in arc.unpack.items():
                if role in tok.parts:
                    b[var] = tok.parts[role]
    return b


def bind_phase(phase: Phase, binding: Mapping[str, Token]) -> Phase:
    """Resolve a `$var` device reference against a transition's binding.

    `device: $gripper` means "the device named by the token the net bound to
    `gripper`" — i.e. the resource lease this transition holds. Holding the
    lease is what authorises commanding that endpoint, so the device can only
    ever be one the net allocated. The device id lives in the token's data,
    keeping `petri/` free of any device concept.

    Phases with a literal device id, or with no command, pass through.
    """
    cmd = phase.command
    if cmd is None or not cmd.device_id.startswith("$"):
        return phase
    var = cmd.device_id[1:]
    tok = binding.get(var)
    if tok is None:
        raise ValueError(
            f"phase '{phase.name}' names device ${var}, but the transition "
            f"binds no variable '{var}' (bound: {sorted(binding)})"
        )
    device_id = tok.data.get("device")
    if not device_id:
        raise ValueError(
            f"phase '{phase.name}' names device ${var}, but the token bound "
            f"to '{var}' ({tok.label()}) declares no 'device'"
        )
    name = phase.name
    if name == f"{cmd.device_id}.{cmd.name}":  # auto-derived at load
        name = f"{device_id}.{cmd.name}"
    return replace(phase, name=name, command=replace(cmd, device_id=str(device_id)))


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
        prims = gripper_prims(builder(None, {}), 1)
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
        binding = binding_for(t, consumed)
        phases = self.resolver.get_phases(t, self.world, binding)
        inst = self.engine.fire(
            t.id, [tok.id for tok in consumed], phases=phases,
        )

        while inst.state == "running":
            for prim in phases[inst.phase_index].primitives:
                step(self.world, prim)
            self.engine.tick()
        return t.id
