"""Background scheduler that keeps the proactive loop ticking without blocking the UI."""

from __future__ import annotations

import asyncio
from typing import Any

from harness.core.events import EventBus, bus as default_bus


class ProactiveService:
    def __init__(
        self,
        engine: Any,
        interval_seconds: float = 30.0,
        event_bus: EventBus | None = None,
        dry_run: bool = False,
    ) -> None:
        self.engine = engine
        self.interval = max(5.0, float(interval_seconds))
        self.bus = event_bus or default_bus
        self.dry_run = dry_run
        self.last_result: dict[str, Any] | None = None
        self.last_error = ""
        self.ticks = 0
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not self.running:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    def trigger(self) -> None:
        self._wake.set()

    async def _loop(self) -> None:
        while True:
            try:
                self.last_result = await self.engine.tick(dry_run=self.dry_run)
                self.ticks += 1
                self.last_error = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive its own failures
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.bus.publish(
                    "proactive.error", {"error": self.last_error},
                    source="proactive", severity="error",
                )
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "interval_seconds": self.interval,
            "dry_run": self.dry_run,
            "ticks": self.ticks,
            "last_error": self.last_error,
            "last_result": self.last_result,
        }
