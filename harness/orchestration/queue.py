"""Dependency-aware async task queue with mid-flight steering.

Tasks are submitted with `depends_on`; the queue only starts a task once its dependencies
finished. Steering is real: `cancel` prevents a queued task from starting, and the running
coroutine is cancelled at its next await point.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from harness.core.events import EventBus, bus as default_bus


@dataclass(slots=True)
class Task:
    id: str
    name: str
    coro_factory: Callable[[], Awaitable[Any]]
    depends_on: tuple[str, ...] = ()
    state: str = "queued"  # queued | running | done | failed | cancelled
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    error: str = ""
    result: Any = None
    steer: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "depends_on": list(self.depends_on),
            "state": self.state,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "steer": self.steer,
        }


class TaskQueue:
    def __init__(
        self,
        concurrency: int = 3,
        event_bus: EventBus | None = None,
    ) -> None:
        self.concurrency = concurrency
        self.bus = event_bus or default_bus
        self.tasks: dict[str, Task] = {}
        self._running: dict[str, asyncio.Task[Any]] = {}
        self._wake = asyncio.Event()
        self._loop_task: asyncio.Task[None] | None = None
        self._stopped = False

    # -- lifecycle -----------------------------------------------------
    def start(self) -> None:
        if self._loop_task is None or self._loop_task.done():
            self._stopped = False
            self._loop_task = asyncio.create_task(self._dispatch_loop())

    async def stop(self) -> None:
        self._stopped = True
        self._wake.set()
        for task in list(self._running.values()):
            task.cancel()
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    # -- submission ----------------------------------------------------
    def submit(
        self,
        name: str,
        coro_factory: Callable[[], Awaitable[Any]],
        depends_on: tuple[str, ...] = (),
    ) -> Task:
        task = Task(id=f"t-{uuid.uuid4().hex[:8]}", name=name,
                    coro_factory=coro_factory, depends_on=depends_on)
        self.tasks[task.id] = task
        self.bus.publish("task.queued", {"id": task.id, "name": name}, source="orchestration")
        self._wake.set()
        return task

    def cancel(self, task_id: str, reason: str = "operator cancel") -> Task | None:
        task = self.tasks.get(task_id)
        if task is None:
            return None
        task.steer = reason
        if task.state == "queued":
            task.state = "cancelled"
            task.finished_at = time.time()
        elif task.id in self._running:
            self._running[task.id].cancel()
        self.bus.publish(
            "task.cancelled", {"id": task_id, "reason": reason},
            source="orchestration", severity="warn",
        )
        return task

    def steer(self, task_id: str, instruction: str) -> Task | None:
        task = self.tasks.get(task_id)
        if task is not None:
            task.steer = instruction
            self.bus.publish(
                "task.steered", {"id": task_id, "instruction": instruction},
                source="orchestration",
            )
        return task

    # -- dispatch ------------------------------------------------------
    def _ready(self) -> Task | None:
        for task in self.tasks.values():
            if task.state != "queued":
                continue
            deps = [self.tasks.get(dep) for dep in task.depends_on]
            if any(dep is None or dep.state not in ("done", "failed", "cancelled") for dep in deps):
                continue
            if any(dep.state != "done" for dep in deps if dep is not None):
                task.state = "failed"
                task.error = "dependency did not complete"
                continue
            return task
        return None

    async def _dispatch_loop(self) -> None:
        while not self._stopped:
            while len(self._running) < self.concurrency:
                task = self._ready()
                if task is None:
                    break
                task.state = "running"
                task.started_at = time.time()
                self._running[task.id] = asyncio.create_task(self._run(task))
                self.bus.publish("task.started", {"id": task.id, "name": task.name},
                                 source="orchestration")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    async def _run(self, task: Task) -> None:
        try:
            task.result = await task.coro_factory()
            task.state = "done"
        except asyncio.CancelledError:
            task.state = "cancelled"
        except Exception as exc:  # noqa: BLE001 - a task may never take down the queue
            task.state = "failed"
            task.error = f"{type(exc).__name__}: {exc}"
        finally:
            task.finished_at = time.time()
            self._running.pop(task.id, None)
            self.bus.publish(
                f"task.{task.state}",
                {
                    "id": task.id,
                    "name": task.name,
                    "error": task.error,
                    "seconds": round((task.finished_at or 0) - (task.started_at or 0), 3),
                },
                source="orchestration",
                severity="error" if task.state == "failed" else "info",
            )
            self._wake.set()

    def snapshot(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for task in self.tasks.values():
            counts[task.state] = counts.get(task.state, 0) + 1
        return {
            "concurrency": self.concurrency,
            "tasks": [t.as_dict() for t in list(self.tasks.values())[-50:]],
            "states": counts,
            "running": len(self._running),
        }
