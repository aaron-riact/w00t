from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from petri.engine import PetriEngine
from petri.net import Phase, Transition
from petri.scheduler import Choice, FirstAvailable, Scheduler
from petri.scenarios import load_scenario
from petri.tokens import Token
from device.base import Command, CommandStatus, DeviceError, DeviceRegistry
from device.mock import mock_registry
from world.factory import build_registry
from world import World, step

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
    """Resolves a transition's declared phases, binding `$var` devices.

    Nets declare the commands they dispatch, so there is nothing left to
    project: resolution is substitution. `registry` is retained because the
    server driver hands one over when it provisions devices.
    """

    def __init__(self, registry=None) -> None:
        self.registry = registry

    def get_phases(self, t, w, binding):
        return [p.bind(binding) for p in t.static_phases]


class PetriWorldDriver:
    def __init__(
        self,
        net,
        world: World,
        resolver: Optional[PhaseResolver] = None,
        scheduler: Optional[Scheduler] = None,
        registry: Optional[DeviceRegistry] = None,
    ) -> None:
        self.net = net
        self.world = world
        self.engine = PetriEngine(net)
        self.resolver = resolver or ExecutorResolver()
        self.scheduler = scheduler or FirstAvailable()
        # Synchronous counterpart of the server's DeviceMonitor. Declared
        # command phases need something to issue and complete them; here that
        # is done inline, so the devices must finish at issue (duration 0).
        self.registry = registry or self._build_registry()

    def _build_registry(self) -> DeviceRegistry:
        if self.net.world_spec:
            return build_registry(
                self.net.world_spec, self.world,
                machine_duration=0, arm_duration=0, gripper_duration=0,
            )
        return mock_registry(self.net.devices, duration=0)

    def _run_command(self, inst) -> bool:
        """Issue the current phase's command and complete it. False if the
        command failed (the instance is failed with the reason)."""
        cmd = inst.phases[inst.phase_index].command
        try:
            device = self.registry.get(cmd.device_id)
            handle = device.issue(Command(cmd.name, cmd.args))
        except DeviceError as e:
            self.engine.fail(inst.id, str(e))
            return False
        result = handle.result()
        if result is None:
            self.engine.fail(
                inst.id,
                f"{cmd.device_id}.{cmd.name} did not finish at issue — the "
                f"headless driver needs zero-duration devices",
            )
            return False
        if result.status is not CommandStatus.SUCCEEDED:
            self.engine.fail(inst.id, result.message or "command failed")
            return False
        self.engine.complete_phase(inst.id)
        return True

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
        binding = PetriEngine.binding_for(t, consumed)
        phases = self.resolver.get_phases(t, self.world, binding)
        inst = self.engine.fire(
            t.id, [tok.id for tok in consumed], phases=phases,
        )

        while inst.state == "running":
            phase = inst.phases[inst.phase_index]
            if phase.command is not None:
                if not self._run_command(inst):
                    break
                continue          # command phases advance on completion, not tick
            for prim in phase.primitives:
                step(self.world, prim)
            self.engine.tick()
        return t.id
