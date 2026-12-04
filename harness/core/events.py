"""In-process pub/sub used by the proactive loop and the live UI feed."""

from __future__ import annotations

import asyncio
import itertools
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

_counter = itertools.count(1)


@dataclass(slots=True)
class Event:
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    source: str = "harness"
    severity: str = "info"  # info | warn | error | action
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    seq: int = field(default_factory=lambda: next(_counter))
    ts: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "seq": self.seq,
            "ts": self.ts,
            "kind": self.kind,
            "source": self.source,
            "severity": self.severity,
            "payload": self.payload,
        }


class EventBus:
    def __init__(self, history: int = 500) -> None:
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._history: deque[Event] = deque(maxlen=history)
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, kind: str, payload: dict[str, Any] | None = None, *,
                source: str = "harness", severity: str = "info") -> Event:
        event = Event(kind=kind, payload=payload or {}, source=source, severity=severity)
        self._history.append(event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
        return event

    def publish_threadsafe(self, kind: str, payload: dict[str, Any] | None = None, *,
                           source: str = "harness", severity: str = "info") -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(
                lambda: self.publish(kind, payload, source=source, severity=severity)
            )
        else:
            self.publish(kind, payload, source=source, severity=severity)

    def subscribe(self) -> asyncio.Queue[Event]:
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        self._subscribers.discard(queue)

    @property
    def subscribers(self) -> int:
        return len(self._subscribers)

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        items = list(self._history)[-limit:]
        return [event.as_dict() for event in items]


bus = EventBus()
