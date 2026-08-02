from __future__ import annotations

import copy
import logging
from typing import Any, Dict, List, Optional

from petri.engine import PetriEngine, TransitionInstance
from petri.net import Phase, Transition
from petri.server import PhaseDriver
from petri.tokens import Token
from device.base import DeviceRegistry
from world import MoveTo, step
from world.factory import DEFAULT_WORLD_SPEC, build_registry
from world.petri_driver import (
    PhaseResolver, ExecutorResolver, preview_transition,
)


logger = logging.getLogger(__name__)
if not logger.handlers:
    h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(h)
    logger.setLevel(logging.INFO)


class WorldPhaseDriver(PhaseDriver):
    """PhaseDriver that resolves and executes world-model primitives.

    Also builds a device registry of simulated adapters over its World, so
    a Session can provision device requirements and drive device-command
    phases. The registry is rebuilt on reset (devices hold a reference to
    the (fresh) world). A `world_spec` (a scenario's `world:` block) selects
    which drivers exist; without one, the canonical cell is built.
    """

    def __init__(
        self,
        world,
        resolver: Optional[PhaseResolver] = None,
        machine_duration: Optional[float] = None,
        arm_duration: Optional[float] = None,
        gripper_duration: Optional[float] = None,
        world_spec: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        self.world = world
        self._clean_world = copy.deepcopy(world)
        self._machine_duration = machine_duration
        self._arm_duration = arm_duration
        self._gripper_duration = gripper_duration
        self.world_spec = world_spec if world_spec is not None else DEFAULT_WORLD_SPEC
        self.registry = self._build_registry()
        self.resolver = resolver or ExecutorResolver(self.registry)

    def _build_registry(self) -> DeviceRegistry:
        return build_registry(
            self.world_spec, self.world,
            machine_duration=self._machine_duration,
            arm_duration=self._arm_duration,
            gripper_duration=self._gripper_duration,
        )

    def reset(self) -> None:
        self.world = copy.deepcopy(self._clean_world)
        self.registry = self._build_registry()
        if isinstance(self.resolver, ExecutorResolver) and self.resolver.registry is not None:
            self.resolver.registry = self.registry

    def resolve_phases(self, t: Transition, consumed: List[Token]) -> List[Phase]:
        binding = self._binding(t, consumed)
        return self.resolver.get_phases(t, self.world, binding)

    @property
    def source_name(self) -> str:
        return "executor" if isinstance(self.resolver, ExecutorResolver) else "yaml"

    def before_tick(self, engine: PetriEngine) -> None:
        for inst in list(engine.instances.values()):
            if inst.state != "running":
                continue
            phase = inst.phases[inst.phase_index]
            for prim in phase.primitives:
                self._exec_prim(prim)

    def log_state(self, engine: PetriEngine) -> None:
        w = self.world
        g1 = w.arm.gripper1
        g2 = w.arm.gripper2
        logger.info(
            "world: tick=%-3d arm=%-9s g1=%-18s g2=%-18s src=%-2d out=%-2d  "
            "sta=%-12s bay1=%-12s bay2=%-12s",
            engine.clock,
            w.arm.position.name,
            f"{g1.id}({g1.state.name})" if g1 else "-",
            f"{g2.id}({g2.state.name})" if g2 else "-",
            len(w.source),
            len(w.output),
            self._vise_summary(w.station),
            self._vise_summary(w.cnc.bay1),
            self._vise_summary(w.cnc.bay2),
        )

    def enrich_snapshot(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        w = self.world
        snapshot["world"] = {
            "source_count": len(w.source),
            "output_count": len(w.output),
            "arm_position": w.arm.position.name,
            "gripper1": None if w.arm.gripper1 is None else w.arm.gripper1.state.name,
            "gripper2": None if w.arm.gripper2 is None else w.arm.gripper2.state.name,
            "station_vise": self._vise_state(w.station),
            "cnc_bay1": self._vise_state(w.cnc.bay1),
            "cnc_bay2": self._vise_state(w.cnc.bay2),
        }
        # Truthful pre-fire display: with an ExecutorResolver + registry,
        # attach the device-command phases each transition would resolve to
        # (what before_fire will actually run). Best-effort — when the plan
        # can't be built in the current world, the YAML phases stand.
        if isinstance(self.resolver, ExecutorResolver):
            for tdict in snapshot["net"]["transitions"]:
                phases = tdict.get("phases") or []
                duration = phases[0].get("duration", 1) if phases else 1
                projected = preview_transition(
                    tdict["id"], self.world, self.resolver.registry, duration
                )
                if projected is not None:
                    tdict["resolved_phases"] = [p.name for p in projected]
        return snapshot

    @staticmethod
    def _vise_summary(v):
        if v is None:
            return "-"
        p = v.part
        return f"{v.id}={p.id}({p.state.name})" if p else f"{v.id}=empty"

    @staticmethod
    def _vise_state(v):
        if v is None:
            return None
        return {
            "id": v.id,
            "part": None if v.part is None else v.part.state.name,
        }

    @staticmethod
    def _binding(t: Transition, consumed: List[Token]) -> Dict[str, Token]:
        b: Dict[str, Token] = {}
        for arc, tok in zip(t.consume, consumed):
            b[arc.bind] = tok
            if arc.unpack:
                for role, var in arc.unpack.items():
                    if role in tok.parts:
                        b[var] = tok.parts[role]
        return b

    def _exec_prim(self, prim) -> None:
        if isinstance(prim, MoveTo) and self.world.arm.position == prim.target:
            return
        step(self.world, prim)
