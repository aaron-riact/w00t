# world

The simulated plant behind the device port.

## World model (`__init__.py`)

A `World` holding two CNC vises (`vA`, `vB`), a station, a source of
raw parts, an output bin, and a robot arm with a fork (carries vises)
and two grippers (carry parts).  State transitions happen through
primitives: `MoveTo`, `PickPart`, `PlacePart`, `PickVise`, `PlaceVise`,
`Process`, etc.  Each validates invariants (capacity, position, state)
and raises on a physically dangerous action.  Provenance (`DERIVED` /
`OBSERVED` / override) is tracked per path for the trust barrier.

## Driver (`factory.py`, `server_driver.py`)

`factory.build_driver` builds a `WorldPhaseDriver` from a scenario's
`world:` block: a `DeviceRegistry` of simulated adapters
(`device/world.py`) over one shared `World`, plus snapshot enrichment
for the UI's world panel.  The net dispatches declared device commands
through the same `DeviceMonitor` it would use for real hardware; the
world is what answers them in simulation.
