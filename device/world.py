"""World-model simulated adapters over the shared `World`.

Each adapter is a `Device` speaking the confirmed vocabulary:

    machine   {run, door, chuck}
    arm       {moveJ, moveL}
    gripper1/2 {grasp, release}

Commands validate their preconditions (world-model owned), then apply
their state *effect* to the shared World and mark the touched state
DERIVED. Vise transfer is not a command of its own: it follows from an
arm move on the fork TCP (`ArmDevice._transfer_vise`).
"""
from __future__ import annotations

import asyncio
from typing import Optional, Set

from world import (
    ArmPos, ArmState, MoveTo, World, advance_parts, mark_derived,
    run_precondition_error, step,
    PickPart, PickSource, PickVise, PlaceOutput, PlacePart, PlaceVise,
)
from .base import (
    Command, CommandHandle, Device, PreconditionError,
)

ARM_TARGETS = {
    "station": ArmPos.STATION,
    "cnc": ArmPos.CNC,
    "source": ArmPos.SOURCE,
    "output": ArmPos.OUTPUT,
}

MACHINE_CAPABILITIES: Set[str] = {"run", "door", "chuck"}
ARM_CAPABILITIES: Set[str] = {"moveJ", "moveL"}
GRIPPER_CAPABILITIES: Set[str] = {"grasp", "release"}


class WorldDevice(Device):
    """Base for simulated devices backed by a shared World.

    Every command is an async operation: issue begins the effect
    (`begin`), the command runs on the event loop publishing progress for
    `duration`, and the completion effect (`complete`) is applied when it
    finishes. Preconditions are refused synchronously at issue. A zero
    duration completes synchronously at issue — no event loop needed, so
    tests can drive devices with plain synchronous calls.
    """

    def __init__(
        self,
        device_id: str,
        capabilities: Set[str],
        world: World,
        *,
        duration: float = 0,
        progress_steps: int = 5,
    ) -> None:
        super().__init__(device_id, capabilities)
        self.world = world
        self._duration = duration
        self._progress_steps = max(1, progress_steps)
        self._tasks = {}

    #: State paths each command's preconditions consult, keyed by command
    #: name and declared beside the refusal logic that reads them — the
    #: trust barrier asks the device (`precondition_paths`), so there is
    #: no second, hand-mirrored table to fall out of sync.
    PRECONDITION_PATHS: dict = {}

    # ------------------------------------------------------------------ #
    # Subclass hooks                                                      #
    # ------------------------------------------------------------------ #
    def precondition_error(self, command: Command) -> Optional[str]:
        return None

    def precondition_paths(self, command: Command) -> tuple:
        """State paths this command's preconditions consult.

        Overridden where the set depends on the command's arguments or the
        device instance (which gripper, whether a move rides the fork).
        """
        return tuple(self.PRECONDITION_PATHS.get(command.name, ()))

    def begin(self, command: Command) -> None:
        """Start a command's observable effect (e.g. machining while running)."""

    def abort(self, command: Command) -> None:
        """Undo `begin`'s observable effect.

        Runs when a command ends without completing — cancelled, or its
        completion raised. Without it a standing effect outlives its
        command: a cancelled `machine.run` left `machining` latched, and
        door, chuck and run were refused forever.
        """

    def complete(self, command: Command) -> None:
        """Apply the command's effect."""
        raise NotImplementedError

    # ------------------------------------------------------------------ #
    # Device plumbing                                                     #
    # ------------------------------------------------------------------ #
    def _do_issue(self, command: Command) -> CommandHandle:
        handle = CommandHandle(command, on_cancel=self._cancel)
        err = self.precondition_error(command)
        if err is not None:
            handle._start()
            handle._fail(err)
            return handle
        self.begin(command)
        if self._duration <= 0:
            handle._start()
            try:
                self.complete(command)
            except Exception as e:
                # Same failure report as the timed path: a world-model
                # violation is this device's refusal, not the caller's
                # crash — a raw escape here killed the pump in server mode
                # and the whole run in headless mode.
                self.abort(command)
                handle._fail(f"{type(e).__name__}: {e}")
            else:
                handle._succeed()
        else:
            task = asyncio.get_running_loop().create_task(self._drive(handle))
            self._tasks[handle] = task
        return handle

    def _cancel(self, handle: CommandHandle) -> None:
        task = self._tasks.pop(handle, None)
        if task is not None:
            task.cancel()

    async def _drive(self, handle: CommandHandle) -> None:
        try:
            handle._start()
            step_dur = self._duration / self._progress_steps
            for i in range(1, self._progress_steps + 1):
                await asyncio.sleep(step_dur)
                handle._publish(i / self._progress_steps)
            self.complete(handle.command)
            handle._succeed()
        except asyncio.CancelledError:
            self.abort(handle.command)
        except Exception as e:
            # A world-model violation raised by `complete` is this device's
            # failure report — surface it as a failed command. Letting it
            # escape orphans the task and the handle never terminates, so
            # every waiter hangs forever.
            self.abort(handle.command)
            handle._fail(f"{type(e).__name__}: {e}")
        finally:
            self._tasks.pop(handle, None)


class MachineDevice(WorldDevice):
    """The CNC. run is timed; door/chuck are trivial flips."""

    PRECONDITION_PATHS = {
        "run": (("cnc", "machining"), ("cnc", "door"), ("cnc", "chuck"),
                ("cnc", "bay1"), ("cnc", "bay2")),
        "door": (("cnc", "machining"),),
        "chuck": (("cnc", "machining"),),
    }

    def __init__(self, world: World, **kwargs) -> None:
        super().__init__("machine", MACHINE_CAPABILITIES, world, **kwargs)

    def precondition_error(self, command: Command) -> Optional[str]:
        if command.name == "run":
            return run_precondition_error(self.world)
        if command.name in ("door", "chuck"):
            if self.world.cnc.machining:
                return "cannot move door/chuck while machining"
        return None

    def begin(self, command: Command) -> None:
        if command.name == "run":
            self.world.cnc.machining = True
            mark_derived(self.world, "cnc", "machining")

    def abort(self, command: Command) -> None:
        if command.name == "run":
            # A run that never completed machined nothing: parts do not
            # advance, and the spindle stops.
            self.world.cnc.machining = False
            mark_derived(self.world, "cnc", "machining")

    def complete(self, command: Command) -> None:
        w = self.world
        if command.name == "door":
            w.cnc.door = command.args.get("action") == "open"
            mark_derived(w, "cnc", "door")
        elif command.name == "chuck":
            w.cnc.chuck = command.args.get("action") == "clamp"
            mark_derived(w, "cnc", "chuck")
        elif command.name == "run":
            advance_parts(self.world)
            self.world.cnc.machining = False
            mark_derived(self.world, "cnc", "machining")
            for bay in (self.world.cnc.bay1, self.world.cnc.bay2):
                if bay is not None and bay.part is not None:
                    mark_derived(self.world, "part", bay.part.id, "state")


class ArmDevice(WorldDevice):
    """The robot arm. moveJ and moveL share the same effect (final pose).

    A move may name the `tcp` it moves — the tool centre point, as a real
    controller would. The set is open and per-cell: one per gripper, one for
    the fork, and any number of arbitrary points used purely for motion.
    Only `FORK_TCP` has a state effect, because only the fork carries a vise;
    every other TCP is positioning. An unconfigured TCP is refused rather
    than silently treated as motion, so a mistyped `fork` cannot leave the
    net believing a vise moved while the world says otherwise.
    """

    #: The one TCP whose approach transfers a vise. See `complete`.
    FORK_TCP = "fork"
    DEFAULT_TCPS = frozenset({FORK_TCP, "gripper1", "gripper2"})

    _MOVE_PATHS = (("arm", "state"), ("arm", "position"))
    #: A fork move also transfers a vise, so its effect consults the fork
    #: and every support the vise could come from or go to.
    _FORK_PATHS = _MOVE_PATHS + (
        ("arm", "fork"), ("station",), ("cnc", "bay1"), ("cnc", "bay2"))

    def __init__(self, world: World, *, tcps=None, **kwargs) -> None:
        super().__init__("arm", ARM_CAPABILITIES, world, **kwargs)
        self.tcps = frozenset(self.DEFAULT_TCPS if tcps is None else tcps)

    def precondition_paths(self, command: Command) -> tuple:
        if command.args.get("tcp") == self.FORK_TCP:
            return self._FORK_PATHS
        return self._MOVE_PATHS

    def precondition_error(self, command: Command) -> Optional[str]:
        target = ARM_TARGETS.get(command.args.get("target", ""))
        if target is None:
            return f"unknown target {command.args.get('target')!r}"
        if not self.world.arm.idle:
            return "arm is not idle"
        tcp = command.args.get("tcp")
        if tcp is not None and tcp not in self.tcps:
            return f"unconfigured tcp {tcp!r} (configured: {sorted(self.tcps)})"
        # A move to where the arm already stands is accepted and does nothing,
        # matching `step`. Declared command chains name their targets
        # unconditionally, so refusing here would fail the instance for a
        # command real hardware takes happily.
        return None

    def begin(self, command: Command) -> None:
        # The arm is busy for the whole flight of the move: every "arm is
        # not idle" precondition — this device's and the grippers' — must
        # see the motion, or a concurrent grasp checks stale state at the
        # old pose.
        self.world.arm.state = ArmState.MOVING
        mark_derived(self.world, "arm", "state")

    def abort(self, command: Command) -> None:
        # The move ended without completing; the sim has no mid-way pose,
        # so the arm stops where it last verifiably stood.
        self.world.arm.state = ArmState.IDLE
        mark_derived(self.world, "arm", "state")

    def complete(self, command: Command) -> None:
        target = ARM_TARGETS.get(command.args.get("target", ""))
        if target is None:
            raise PreconditionError(self.id, command.name, "unknown target")
        # The motion is over before its effect lands; `step` owns the
        # marking-true state change and asserts on an idle arm.
        self.world.arm.state = ArmState.IDLE
        step(self.world, MoveTo(target))
        if command.args.get("tcp") == self.FORK_TCP:
            self._transfer_vise(command)
        mark_derived(self.world, "arm", "position")
        mark_derived(self.world, "arm", "state")

    def _transfer_vise(self, command: Command) -> None:
        """Approaching on the fork TCP takes or leaves a vise.

        The fork is passive — nothing actuates it — so the transfer is a
        consequence of the approach, and thereafter the vise simply rides the
        arm. Which way round is not worth declaring: an empty fork at an
        occupied support can only collect, and a loaded fork at a free one can
        only deposit, so the two cases are mutually exclusive.

        `vise` names which one to collect, needed only because both CNC bays
        share the single `cnc` position today. Bay-level poses will remove it.
        """
        w = self.world
        if w.arm.fork is None:
            step(w, PickVise(id=command.args.get("vise")))
        else:
            step(w, PlaceVise())
        mark_derived(w, "arm", "fork")
        # The transfer also moved a vise on or off a support — that support
        # is now simulated state too. At the CNC both bays are marked: which
        # one the vise used is the sim's choice, and over-marking only makes
        # the barrier stricter.
        if w.arm.position is ArmPos.STATION:
            mark_derived(w, "station")
        else:
            mark_derived(w, "cnc", "bay1")
            mark_derived(w, "cnc", "bay2")


class GripperDevice(WorldDevice):
    """gripper1 / gripper2 — a binary clamp.

    `grasp` closes on whatever is in front of it, `release` opens. They are
    two commands rather than one with a direction argument because that is
    how a gripper is addressed: the two have different preconditions, take
    different arguments as they grow (a grasp force, a release clearance),
    and either can be absent on a real device. A capability set is also the
    unit a net declares and `provision` checks, so as one command they were
    indistinguishable to everything upstream of this class.

    Where the part comes from or goes to is not an argument: it follows from
    where the arm was sent, which is the arm's business.
    """

    def __init__(self, device_id: str, world: World, **kwargs) -> None:
        if device_id not in ("gripper1", "gripper2"):
            raise ValueError(f"unknown gripper device {device_id!r}")
        super().__init__(device_id, GRIPPER_CAPABILITIES, world, **kwargs)
        self.gripper = int(device_id[-1])

    def precondition_paths(self, command: Command) -> tuple:
        base = (("arm", "state"), ("arm", "position"),
                ("arm", f"gripper{self.gripper}"))
        if command.name == "grasp":
            return base + (("station",), ("source",))
        return base + (("station",), ("output",))

    def precondition_error(self, command: Command) -> Optional[str]:
        w = self.world
        if not w.arm.idle:
            return "arm is not idle"
        if command.name == "grasp":
            if w.arm.gripper(self.gripper) is not None:
                return "gripper is not empty"
            if w.arm.position is ArmPos.STATION:
                if w.station is None or w.station.part is None:
                    return "no part at station to grasp"
            elif w.arm.position is ArmPos.SOURCE:
                if not w.source:
                    return "source is empty"
            else:
                return "arm must be at station or source to grasp"
        else:
            if w.arm.gripper(self.gripper) is None:
                return "gripper is empty"
            if w.arm.position is ArmPos.STATION:
                if w.station is None or w.station.part is not None:
                    return "no empty vise at station to release into"
            elif w.arm.position is not ArmPos.OUTPUT:
                return "arm must be at station or output to release"
        return None

    def complete(self, command: Command) -> None:
        w = self.world
        part = w.arm.gripper(self.gripper)
        if command.name == "grasp":
            if w.arm.position is ArmPos.STATION:
                step(w, PickPart(self.gripper))
                mark_derived(w, "station")
            else:
                step(w, PickSource(self.gripper))
                mark_derived(w, "source")
            part = w.arm.gripper(self.gripper)
        else:
            if w.arm.position is ArmPos.STATION:
                step(w, PlacePart(self.gripper))
                mark_derived(w, "station")
            else:
                step(w, PlaceOutput(self.gripper))
                mark_derived(w, "output")
        if part is not None:
            mark_derived(w, "part", part.id, "state")
