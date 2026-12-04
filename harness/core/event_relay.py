"""Cross-process event journal for the live UI feed.

The UI and the gateway run as separate processes, each with its own in-memory
:class:`~harness.core.events.EventBus`. Events produced by the gateway (webhooks) would
otherwise only be visible inside the gateway process. They are appended to a small JSONL
journal under the shared state directory; the UI tails the journal and republishes each
record on its own bus, so it reaches the WebSocket feed exactly like in-process events.

The journal is append-only and written with a single ``os.write`` per record, so the
reader only ever sees whole lines. A record is a plain dict shaped like ``Event.as_dict``
(``kind``, ``payload``, ``source``, ``severity``, ``ts``, optional ``id``).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from harness.core.events import EventBus


class EventJournal:
    """Append-only JSONL journal shared by the gateway writer and the UI reader."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._offset = 0

    def append(self, record: dict[str, Any]) -> None:
        line = (json.dumps(record, default=str, ensure_ascii=False) + "\n").encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)

    def seek_end(self) -> None:
        try:
            self._offset = self.path.stat().st_size
        except FileNotFoundError:
            self._offset = 0

    def read_new(self) -> list[dict[str, Any]]:
        """Return records appended since the last call; a partial trailing line is left unread."""
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return []
        if size < self._offset:
            self._offset = 0  # the file was truncated or replaced
        if size == self._offset:
            return []
        with self.path.open("rb") as handle:
            handle.seek(self._offset)
            chunk = handle.read(size - self._offset)
        end = chunk.rfind(b"\n")
        if end < 0:
            return []
        complete = chunk[: end + 1]
        self._offset += len(complete)
        records: list[dict[str, Any]] = []
        for raw in complete.splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
        return records


async def forward_journal(
    journal: EventJournal, bus: EventBus, *, poll_s: float = 0.5
) -> None:
    """Tail ``journal`` forever and publish each record on ``bus``.

    Starts at the current end of the file: history is owned by the UI's own bus, and
    replaying old gateway records on every restart would duplicate them in the feed.
    """
    journal.seek_end()
    while True:
        try:
            for record in journal.read_new():
                payload = record.get("payload")
                bus.publish(
                    str(record.get("kind") or "gateway.event"),
                    payload if isinstance(payload, dict) else {"value": payload},
                    source=str(record.get("source") or "gateway"),
                    severity=str(record.get("severity") or "info"),
                )
        except Exception:  # noqa: BLE001 - a feed bridge must never take the UI down
            pass
        await asyncio.sleep(poll_s)


def journal_writer(state_dir: Path) -> EventJournal:
    return EventJournal(Path(state_dir) / "events.jsonl")


def record_for(
    kind: str,
    payload: dict[str, Any],
    *,
    source: str = "gateway",
    severity: str = "info",
) -> dict[str, Any]:
    """Build a journal record with the same shape as ``Event.as_dict``."""
    return {
        "kind": kind,
        "payload": payload,
        "source": source,
        "severity": severity,
        "ts": time.time(),
    }
