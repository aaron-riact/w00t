"""Device port — the convergence seam between the petri runtime and hardware.

A device is a set of capabilities. `Device.issue(command)` starts an
operation and returns a `CommandHandle` — a stream of events that
terminates in a result ("a command is a stream of events that terminates
in a result").

Devices are addressable by id through a `DeviceRegistry`. The host owns
transport connections (auth, retry, reconnect); the runtime is provisioned
with devices through the registry. Binding/unbinding is a registry-level
lifecycle — connect/disconnect/simulate are calls to the provisioning layer.

This module is deliberately free of any concrete capability vocabulary:
those live with each device implementation (see `world.py`, and the
provisioning requirements declared by a net).
"""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Callable, Dict, List, Mapping, Optional, Set


class CommandStatus(Enum):
    ACCEPTED = auto()
    RUNNING = auto()
    SUCCEEDED = auto()
    FAILED = auto()
    CANCELED = auto()


@dataclass(frozen=True)
class Command:
    """A named operation addressed to one device, with freeform args.

    `name` is the capability the device must expose (validated against
    `Device.supported_commands()` at issue time). `args` carries the
    command's inputs; the world model reasons about a command's *effect*
    (preconditions + state changes), not its name.
    """
    name: str
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CommandEvent:
    """One event in a command's stream.

    Progress is advisory and may be None. `status` is RUNNING for
    progress events; the terminal event carries the final status.
    """
    status: CommandStatus = CommandStatus.RUNNING
    progress: Optional[float] = None
    message: str = ""


@dataclass(frozen=True)
class CommandResult:
    """The terminal outcome awaited via `CommandHandle.wait()`."""
    status: CommandStatus
    message: str = ""
    value: Any = None


class CommandHandle:
    """A live command: a stream of events that terminates in a result.

    The consumer sees `status()`, `progress()` (last-value cache),
    `result()` (the terminal outcome, once known), `events()` (the
    stream), `wait()` (awaits the terminal result), and `cancel()`.
    The device drives it through the provider methods (`_start` /
    `_publish` / `_succeed` / `_fail`).

    Construction needs no running event loop: events are buffered until
    a consumer subscribes via `events()`/`wait()`.
    """

    def __init__(
        self,
        command: Command,
        on_cancel: Optional[Callable[["CommandHandle"], None]] = None,
    ) -> None:
        self.command = command
        self._on_cancel = on_cancel
        self._status = CommandStatus.ACCEPTED
        self._progress: Optional[float] = None
        self._result: Optional[CommandResult] = None
        self._buffer: List[CommandEvent] = []
        self._queue: Optional["asyncio.Queue[CommandEvent]"] = None
        self._waiters: Set["asyncio.Future[CommandResult]"] = set()

    # ------------------------------------------------------------------ #
    # Consumer side                                                       #
    # ------------------------------------------------------------------ #
    def status(self) -> CommandStatus:
        return self._status

    def progress(self) -> Optional[float]:
        return self._progress

    def result(self) -> Optional[CommandResult]:
        return self._result

    async def wait(self) -> CommandResult:
        if self._result is not None:
            return self._result
        fut: "asyncio.Future[CommandResult]" = (
            asyncio.get_running_loop().create_future()
        )
        self._waiters.add(fut)
        try:
            return await fut
        finally:
            self._waiters.discard(fut)

    async def events(self):
        """Async generator: yields events until the terminal one."""
        if self._queue is None:
            self._queue = asyncio.Queue()
            for ev in self._buffer:
                self._queue.put_nowait(ev)
            self._buffer = []
        while True:
            ev = await self._queue.get()
            yield ev
            if ev.status is not CommandStatus.RUNNING:
                break

    def cancel(self) -> None:
        if self._on_cancel is not None:
            self._on_cancel(self)
        self._finish(CommandStatus.CANCELED, "canceled", None)

    # ------------------------------------------------------------------ #
    # Provider side (device implementation)                               #
    # ------------------------------------------------------------------ #
    def _emit(self, ev: CommandEvent) -> None:
        if self._queue is not None:
            self._queue.put_nowait(ev)
        else:
            self._buffer.append(ev)

    def _start(self) -> None:
        self._status = CommandStatus.RUNNING
        self._emit(CommandEvent(status=CommandStatus.RUNNING))

    def _publish(self, progress: float, message: str = "") -> None:
        self._progress = progress
        self._emit(
            CommandEvent(status=CommandStatus.RUNNING, progress=progress, message=message)
        )

    def _succeed(self, value: Any = None, message: str = "") -> None:
        self._finish(CommandStatus.SUCCEEDED, message, value)

    def _fail(self, message: str) -> None:
        self._finish(CommandStatus.FAILED, message, None)

    def _finish(self, status: CommandStatus, message: str, value: Any) -> None:
        if self._status not in (CommandStatus.ACCEPTED, CommandStatus.RUNNING):
            return
        self._status = status
        result = CommandResult(status, message, value)
        self._result = result
        self._emit(CommandEvent(status=status, progress=self._progress, message=message))
        for fut in list(self._waiters):
            if not fut.done():
                fut.set_result(result)


class Device(ABC):
    """A set of capabilities addressable by id.

    Concrete devices implement `_do_issue`; `issue` performs the
    capability check shared by all of them. `provider` is a display
    label ("world model (simulated)", or a host/transport label for a
    real adapter).
    """

    def __init__(
        self,
        device_id: str,
        capabilities: Set[str],
        provider: str = "world model (simulated)",
    ) -> None:
        self.id = device_id
        self._capabilities = set(capabilities)
        self.provider = provider

    def supported_commands(self) -> Set[str]:
        return set(self._capabilities)

    def has_command(self, name: str) -> bool:
        return name in self._capabilities

    def issue(self, command: Command) -> CommandHandle:
        self._check_command(command)
        return self._do_issue(command)

    def _check_command(self, command: Command) -> None:
        if command.name not in self._capabilities:
            raise UnknownCommand(
                f"device '{self.id}' has no capability '{command.name}' "
                f"(supports: {sorted(self._capabilities)})"
            )

    @abstractmethod
    def _do_issue(self, command: Command) -> CommandHandle:
        ...


class DeviceError(Exception):
    """Base error for the device layer."""


class PreconditionError(DeviceError):
    """A command's world-model preconditions are not satisfied.

    The command is refused before anything moves (e.g. CNC door open).
    """


class UnknownDevice(DeviceError):
    pass


class UnknownCommand(DeviceError):
    pass


class DeviceUnavailable(DeviceError):
    """A device is known but not bound (disconnected / not provisioned)."""


class CapabilityError(DeviceError):
    """A net-declared requirement is not satisfied by the provisioned device."""


class DeviceRegistry:
    """Addressable device collection; owns the bind/unbind lifecycle.

    The host registers devices and hands the registry to the runtime.
    `provision` validates a net's declared requirements and binds them —
    loudly, before anything moves.
    """

    def __init__(self) -> None:
        self._devices: Dict[str, Device] = {}
        self._bound: Set[str] = set()

    def register(self, device: Device) -> Device:
        if device.id in self._devices:
            raise DeviceError(f"device '{device.id}' already registered")
        self._devices[device.id] = device
        return device

    def unregister(self, device_id: str) -> None:
        self._require(device_id)
        del self._devices[device_id]
        self._bound.discard(device_id)

    def get(self, device_id: str) -> Device:
        self._require(device_id)
        return self._devices[device_id]

    def has(self, device_id: str) -> bool:
        return device_id in self._devices

    def devices(self) -> Set[Device]:
        return set(self._devices.values())

    def bind(self, device_id: str) -> None:
        self._require(device_id)
        self._bound.add(device_id)

    def unbind(self, device_id: str) -> None:
        self._require(device_id)
        self._bound.discard(device_id)

    def is_bound(self, device_id: str) -> bool:
        return device_id in self._bound

    def _require(self, device_id: str) -> None:
        if device_id not in self._devices:
            raise UnknownDevice(f"unknown device '{device_id}'")


def provision(
    registry: DeviceRegistry,
    requirements: Mapping[str, Set[str]],
) -> None:
    """Validate and bind devices against a net's declared requirements.

    `requirements` maps device id → set of required command names. Loud
    failure before anything moves: an unknown device, or a declared
    command the device cannot perform, raises. On success every required
    device is bound.

    A device that is declared but never bound stays available as its
    simulated fallback: the trust barrier still enforces the derived-state
    rule on whatever does move.
    """
    for device_id, commands in requirements.items():
        dev = registry.get(device_id)  # raises UnknownDevice
        missing = sorted(c for c in commands if not dev.has_command(c))
        if missing:
            raise CapabilityError(
                f"device '{device_id}' cannot perform required command(s) "
                f"{missing} (supports: {sorted(dev.supported_commands())})"
            )
        registry.bind(device_id)
