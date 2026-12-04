"""Load and validate `harness/registry.yaml` - the single source of truth."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(slots=True)
class RegisteredIntegration:
    id: str
    repo: str
    url: str
    subsystem: str
    purpose: str
    tier: int
    adapter: str
    implemented: bool
    requires: list[str] = field(default_factory=list)
    default_health: str = "ready-needs-config"
    mcp_tools: list[str] = field(default_factory=list)
    notes: str = ""

    @property
    def module(self) -> str:
        return self.adapter.split(":", 1)[0]

    @property
    def class_name(self) -> str:
        return self.adapter.split(":", 1)[1]

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "repo": self.repo,
            "url": self.url,
            "subsystem": self.subsystem,
            "purpose": self.purpose,
            "tier": self.tier,
            "adapter": self.adapter,
            "implemented": self.implemented,
            "requires": self.requires,
            "default_health": self.default_health,
            "mcp_tools": self.mcp_tools,
            "notes": self.notes,
        }


class RegistryError(RuntimeError):
    pass


class Registry:
    def __init__(self, path: Path, entries: list[RegisteredIntegration]) -> None:
        self.path = path
        self.entries = entries
        self.by_id = {entry.id: entry for entry in entries}

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self):
        return iter(self.entries)

    def get(self, integration_id: str) -> RegisteredIntegration:
        try:
            return self.by_id[integration_id]
        except KeyError:
            raise KeyError(f"unknown integration {integration_id!r}") from None

    def subsystems(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self.entries:
            counts[entry.subsystem] = counts.get(entry.subsystem, 0) + 1
        return dict(sorted(counts.items()))

    @property
    def pending(self) -> list[RegisteredIntegration]:
        return [entry for entry in self.entries if not entry.implemented]


def load_registry(path: Path | None = None) -> Registry:
    from .config import get_config

    path = Path(path or get_config().registry_path)
    if not path.is_file():
        raise RegistryError(f"registry not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = raw.get("repos")
    if not isinstance(rows, list) or not rows:
        raise RegistryError("registry.yaml must contain a non-empty `repos` list")

    entries: list[RegisteredIntegration] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        try:
            entry = RegisteredIntegration(
                id=str(row["id"]),
                repo=str(row["repo"]),
                url=str(row.get("url", "")),
                subsystem=str(row.get("subsystem", "misc")),
                purpose=str(row.get("purpose", "")),
                tier=int(row.get("tier", 1)),
                adapter=str(row["adapter"]),
                implemented=bool(row.get("implemented", False)),
                requires=list(row.get("requires") or []),
                default_health=str(row.get("default_health", "ready-needs-config")),
                mcp_tools=list(row.get("mcp_tools") or []),
                notes=str(row.get("notes", "")),
            )
        except KeyError as exc:
            raise RegistryError(f"row {index} missing required key {exc}") from None
        if entry.id in seen:
            raise RegistryError(f"duplicate integration id {entry.id!r}")
        if ":" not in entry.adapter:
            raise RegistryError(f"{entry.id}: adapter must be 'module:Class'")
        if entry.tier not in (1, 2, 3):
            raise RegistryError(f"{entry.id}: tier must be 1, 2 or 3")
        seen.add(entry.id)
        entries.append(entry)

    return Registry(path, entries)
