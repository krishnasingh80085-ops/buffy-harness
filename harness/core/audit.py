"""Tamper-evident local audit log with a SHA-256 hash chain.

This is the always-available Tier-0 audit sink. When immudb is configured the
`immudb` adapter mirrors the same records into the tamper-proof store.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

_genesis = "0" * 64


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _last_hash(self) -> str:
        if not self.path.is_file():
            return _genesis
        last = _genesis
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    last = json.loads(line)["hash"]
                except (json.JSONDecodeError, KeyError):
                    continue
        return last

    def append(self, actor: str, action: str, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            prev = self._last_hash()
            record = {
                "ts": time.time(),
                "actor": actor,
                "action": action,
                "detail": detail or {},
                "prev": prev,
            }
            body = json.dumps(record, sort_keys=True, separators=(",", ":"))
            record["hash"] = hashlib.sha256((prev + body).encode("utf-8")).hexdigest()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, separators=(",", ":")) + "\n")
            return record

    def read(self, limit: int = 200) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        records: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return records[-limit:]

    def verify_chain(self) -> tuple[bool, str]:
        prev = _genesis
        for index, record in enumerate(self.read(limit=1_000_000)):
            stored = record.pop("hash", None)
            body = json.dumps(record, sort_keys=True, separators=(",", ":"))
            expected = hashlib.sha256((prev + body).encode("utf-8")).hexdigest()
            if stored != expected or record.get("prev") != prev:
                return False, f"chain broken at record {index}"
            prev = stored or _genesis
        return True, f"{len(self.read(limit=1_000_000))} records verified"
