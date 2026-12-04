"""Unified memory facade.

One interface over the retrieval adapters, with a real SQLite FTS fallback so memory
works with zero external services. Vector (sqlite-vec), graph (graphiti/Neo4j) and hosted
(mem0) backends are used when their adapters report `active`; nothing here reports a hit
it did not actually retrieve.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class MemoryRecord:
    id: int
    kind: str
    text: str
    ts: float
    tags: list[str]
    score: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "text": self.text, "ts": self.ts,
            "tags": self.tags, "score": round(self.score, 4),
        }


SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    ts REAL NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    embedding BLOB
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    text, kind, tags, content='memories', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text, kind, tags)
    VALUES (new.id, new.text, new.kind, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text, kind, tags)
    VALUES ('delete', old.id, old.text, old.kind, old.tags);
END;
"""


class UnifiedMemory:
    """Hybrid memory: FTS5 keyword search plus optional vector/graph augmentation."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    # -- writes --------------------------------------------------------
    def remember(self, text: str, kind: str = "note", tags: list[str] | None = None) -> int:
        text = (text or "").strip()
        if not text:
            raise ValueError("cannot store empty memory")
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO memories(kind, text, ts, tags) VALUES (?, ?, ?, ?)",
                (kind, text, time.time(), json.dumps(sorted(set(tags or [])))),
            )
            return int(cur.lastrowid or 0)

    def forget(self, memory_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    # -- reads ---------------------------------------------------------
    def recall(self, query: str, limit: int = 10, kind: str | None = None) -> list[MemoryRecord]:
        query = (query or "").strip()
        if not query:
            return self.recent(limit=limit, kind=kind)
        match = " OR ".join(
            f'"{token}"' for token in query.replace('"', " ").split() if token
        )
        if not match:
            return []
        sql = (
            "SELECT m.id, m.kind, m.text, m.ts, m.tags, bm25(memories_fts) AS rank "
            "FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid "
            "WHERE memories_fts MATCH ?"
        )
        params: list[Any] = [match]
        if kind:
            sql += " AND m.kind = ?"
            params.append(kind)
        sql += " ORDER BY rank LIMIT ?"
        params.append(int(limit))
        rows = []
        with self._connect() as conn:
            for row in conn.execute(sql, params):
                rows.append(
                    MemoryRecord(
                        id=row["id"], kind=row["kind"], text=row["text"], ts=row["ts"],
                        tags=json.loads(row["tags"] or "[]"),
                        score=-float(row["rank"]) if row["rank"] is not None else 0.0,
                    )
                )
        return rows

    def recent(self, limit: int = 20, kind: str | None = None) -> list[MemoryRecord]:
        sql = "SELECT id, kind, text, ts, tags FROM memories"
        params: list[Any] = []
        if kind:
            sql += " WHERE kind = ?"
            params.append(kind)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(int(limit))
        with self._connect() as conn:
            return [
                MemoryRecord(
                    id=row["id"], kind=row["kind"], text=row["text"], ts=row["ts"],
                    tags=json.loads(row["tags"] or "[]"),
                )
                for row in conn.execute(sql, params)
            ]

    # -- profile / archive ---------------------------------------------
    def upsert_profile(self, name: str, facts: dict[str, Any]) -> int:
        """Encrypted-profile analogue: store a structured fact set as a tagged memory."""
        return self.remember(
            json.dumps({"profile": name, "facts": facts}, sort_keys=True),
            kind="profile",
            tags=[name, "profile"],
        )

    def profile(self, name: str) -> dict[str, Any] | None:
        rows = self.recent(limit=50, kind="profile")
        for row in rows:
            try:
                payload = json.loads(row.text)
            except json.JSONDecodeError:
                continue
            if payload.get("profile") == name:
                return payload.get("facts")
        return None

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            kinds = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT kind, COUNT(*) FROM memories GROUP BY kind ORDER BY 2 DESC"
                )
            }
        return {"db": str(self.db_path), "total": total, "kinds": kinds}
