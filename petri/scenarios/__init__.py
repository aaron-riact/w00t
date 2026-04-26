"""Example scenarios. Each module exposes `build()` returning a (PetriNet, dict)
where the dict carries scenario metadata (display name, description, etc.)."""
from . import machine_tending

SCENARIOS = {
    "machine_tending": machine_tending,
}
