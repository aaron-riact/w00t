"""Deterministic test double for the device port.

Runs each command for a duration, publishing evenly-spaced progress
events, then succeeds. A command named in `faults` fails instead. This
proves the `CommandHandle` protocol without any world-model coupling.
"""
from __future__ import annotations

import asyncio
from typing import Dict, Optional, Set

from .base import Command, CommandHandle, Device


class MockDevice(Device):
    def __init__(
        self,
        device_id: str,
        capabilities: Set[str],
        *,
        duration: float = 0.05,
        progress_steps: int = 5,
        faults: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(device_id, capabilities)
        self._duration = duration
        self._progress_steps = max(1, progress_steps)
        self._faults = dict(faults or {})
        self._tasks: Dict[CommandHandle, "asyncio.Task[None]"] = {}

    def _do_issue(self, command: Command) -> CommandHandle:
        handle = CommandHandle(command, on_cancel=self._cancel)
        loop = asyncio.get_running_loop()
        self._tasks[handle] = loop.create_task(self._run(handle, command))
        return handle

    def _cancel(self, handle: CommandHandle) -> None:
        task = self._tasks.pop(handle, None)
        if task is not None:
            task.cancel()

    async def _run(self, handle: CommandHandle, command: Command) -> None:
        try:
            handle._start()
            if command.name in self._faults:
                await asyncio.sleep(self._duration)
                handle._fail(self._faults[command.name])
                return
            step = self._duration / self._progress_steps
            for i in range(1, self._progress_steps + 1):
                await asyncio.sleep(step)
                handle._publish(i / self._progress_steps)
            handle._succeed()
        except asyncio.CancelledError:
            pass
        finally:
            self._tasks.pop(handle, None)
