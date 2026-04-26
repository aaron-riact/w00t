"""petri — a small, modern Petri-net engine for exploring resource-aware flows.

Layers:
    petri.tokens      Token + ResourceToken value types.
    petri.net         Place, Transition, Arc, PetriNet (structure).
    petri.engine     PetriEngine + TransitionInstance (runtime + phases).
    petri.events      Append-only event log used for replay / scrubbing.
    petri.builder     Flow builder API (named graph construction).
    petri.scheduler   Pluggable strategies for auto-fire mode.
    petri.scenarios   Ready-to-run example flows.
    petri.server      FastAPI app + SSE + static frontend.
"""

from .tokens import Token, ResourceToken
from .net import Place, Transition, Arc, PetriNet, Phase
from .engine import PetriEngine, TransitionInstance, InstanceState
from .events import Event, EventLog
from .builder import Flow, ResourcePool
from .scheduler import Scheduler, FirstAvailable, RandomChoice, RoundRobin

__all__ = [
    "Token", "ResourceToken",
    "Place", "Transition", "Arc", "PetriNet", "Phase",
    "PetriEngine", "TransitionInstance", "InstanceState",
    "Event", "EventLog",
    "Flow", "ResourcePool",
    "Scheduler", "FirstAvailable", "RandomChoice", "RoundRobin",
]
