"""petri — small, modern, declarative Petri-net engine.

Layers:
    petri.tokens       Token / ResourceToken / pack — composable token data.
    petri.net          Place, Transition, InputArc, OutputArc, Ref/Pack, PetriNet.
    petri.engine       PetriEngine + TransitionInstance (runtime).
    petri.events       Append-only event log used for replay / scrubbing.
    petri.builder      Flow builder + sugar (consume / emit / emit_pack).
    petri.scheduler    Pluggable strategies for auto-fire mode.
    petri.scenarios    Scenario loader (YAML).
    petri.layout       Node position log (append-only JSONL, last write wins).
    petri.runtime      Session + DeviceMonitor + pump. Transport-free.
    petri.server       FastAPI app + SSE + static frontend, over a Session.
"""

from .tokens import Token, ResourceToken, pack
from .net import (
    DeviceCommand, GoalRule, Group, MacroTransition, MergeNode, Place, Transition,
    PetriNet, Phase, NodeLayout, InputArc, OutputArc, Ref, Pack, StateTransition,
)
from .engine import PetriEngine, TransitionInstance, InstanceState
from .events import Event, EventLog
from .builder import Flow, ResourcePool, consume, emit, emit_pack
from .scheduler import Scheduler, FirstAvailable, RandomChoice, RoundRobin

__all__ = [
    "Token", "ResourceToken", "pack",
    "DeviceCommand", "GoalRule", "Group", "MacroTransition", "MergeNode", "Place", "Transition", "PetriNet", "Phase", "NodeLayout",
    "InputArc", "OutputArc", "Ref", "Pack", "StateTransition",
    "PetriEngine", "TransitionInstance", "InstanceState",
    "Event", "EventLog",
    "Flow", "ResourcePool", "consume", "emit", "emit_pack",
    "Scheduler", "FirstAvailable", "RandomChoice", "RoundRobin",
]
