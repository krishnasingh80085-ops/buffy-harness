"""Dry-run workspace diffs with content-addressed rollback.

A proactive action that touches files must present a reviewable diff before it runs, and
must be reversible afterwards. Every applied change is snapshotted so rollback restores the
exact bytes that were there before.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True)
class FileChange:
    path: str
    before: str
    after: str

    @property
    def diff(self) -> str:
        return "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=f"a/{self.path}",
                tofile=f"b/{self.path}",
                n=3,
            )
        )

    @property
    def kind(self) -> str:
        if not self.before and self.after:
            return "create"
        if self.before and not self.after:
            return "delete"
        return "modify"

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "kind": self.kind,
            "before_sha": _digest(self.before),
            "after_sha": _digest(self.after),
            "diff": self.diff,
            "added": max(0, len(self.after.splitlines()) - len(self.before.splitlines())),
            "removed": max(0, len(self.before.splitlines()) - len(self.after.splitlines())),
        }


@dataclass(slots=True)
class ChangeSet:
    id: str
    title: str
    changes: list[FileChange] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    applied_at: float | None = None
    rolled_back_at: float | None = None

    @property
    def status(self) -> str:
        if self.rolled_back_at:
            return "rolled-back"
        if self.applied_at:
            return "applied"
        return "pending"

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "created_at": self.created_at,
            "applied_at": self.applied_at,
            "rolled_back_at": self.rolled_back_at,
            "diff": "\n".join(change.diff for change in self.changes),
            "files": [change.as_dict() for change in self.changes],
        }


class DiffManager:
    """Stages change sets, applies them inside the sandbox, and can undo them."""

    def __init__(self, root: Path, state_dir: Path) -> None:
        self.root = Path(root)
        self.state_dir = Path(state_dir)
        self.store = self.state_dir / "changesets"
        self.store.mkdir(parents=True, exist_ok=True)

    # -- staging -------------------------------------------------------
    def stage(self, title: str, edits: dict[str, str]) -> ChangeSet:
        changes: list[FileChange] = []
        for rel, after in edits.items():
            target = self._resolve(rel)
            before = target.read_text(encoding="utf-8") if target.is_file() else ""
            changes.append(FileChange(path=rel, before=before, after=after))
        change_set = ChangeSet(id=f"cs-{int(time.time() * 1000)}", title=title, changes=changes)
        self._persist(change_set)
        return change_set

    def get(self, change_set_id: str) -> ChangeSet | None:
        path = self.store / f"{change_set_id}.json"
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        return ChangeSet(
            id=raw["id"],
            title=raw["title"],
            changes=[FileChange(**c) for c in raw.get("changes", [])],
            created_at=raw.get("created_at", 0.0),
            applied_at=raw.get("applied_at"),
            rolled_back_at=raw.get("rolled_back_at"),
        )

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        # ``apply`` writes ``cs-<id>.backup.json`` next to the change set; those files
        # hold the original file contents and are not change sets themselves.
        files = [
            path
            for path in sorted(self.store.glob("cs-*.json"), reverse=True)
            if not path.name.endswith(".backup.json")
        ]
        for path in files[:limit]:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(raw, dict) or "id" not in raw or "title" not in raw:
                continue  # a stray or partial file must not take the panel down
            cs = ChangeSet(
                id=raw["id"], title=raw["title"],
                changes=[FileChange(**c) for c in raw.get("changes", [])],
                created_at=raw.get("created_at", 0.0),
                applied_at=raw.get("applied_at"),
                rolled_back_at=raw.get("rolled_back_at"),
            )
            rows.append(cs.as_dict())
        return rows

    # -- lifecycle -----------------------------------------------------
    def apply(self, change_set_id: str) -> ChangeSet:
        change_set = self.get(change_set_id)
        if change_set is None:
            raise KeyError(f"unknown change set {change_set_id!r}")
        if change_set.applied_at and not change_set.rolled_back_at:
            return change_set
        # Snapshot originals first so a partial failure can be undone.
        backup = self.store / f"{change_set.id}.backup.json"
        backup.write_text(
            json.dumps({c.path: c.before for c in change_set.changes}), encoding="utf-8"
        )
        for change in change_set.changes:
            target = self._resolve(change.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(change.after, encoding="utf-8")
        change_set.applied_at = time.time()
        change_set.rolled_back_at = None
        self._persist(change_set)
        return change_set

    def rollback(self, change_set_id: str) -> ChangeSet:
        change_set = self.get(change_set_id)
        if change_set is None:
            raise KeyError(f"unknown change set {change_set_id!r}")
        backup_path = self.store / f"{change_set.id}.backup.json"
        originals = (
            json.loads(backup_path.read_text(encoding="utf-8"))
            if backup_path.is_file()
            else {c.path: c.before for c in change_set.changes}
        )
        for rel, before in originals.items():
            target = self._resolve(rel)
            if before:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(before, encoding="utf-8")
            elif target.is_file():
                target.unlink()
        change_set.rolled_back_at = time.time()
        self._persist(change_set)
        return change_set

    # -- helpers -------------------------------------------------------
    def _resolve(self, rel: str) -> Path:
        target = (self.root / rel).resolve()
        if not str(target).startswith(str(self.root.resolve())):
            raise ValueError(f"path escapes workspace: {rel}")
        return target

    def _persist(self, change_set: ChangeSet) -> None:
        payload = {
            "id": change_set.id,
            "title": change_set.title,
            "created_at": change_set.created_at,
            "applied_at": change_set.applied_at,
            "rolled_back_at": change_set.rolled_back_at,
            "changes": [
                {"path": c.path, "before": c.before, "after": c.after}
                for c in change_set.changes
            ],
        }
        path = self.store / f"{change_set.id}.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
