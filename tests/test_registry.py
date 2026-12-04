"""Registry invariants: 63 rows, real importable adapters, documented configuration."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from harness.core.adapters import IntegrationAdapter

EXPECTED_COUNT = 63
VALID_TIERS = {1, 2, 3}


def test_registry_has_63_real_entries(registry):
    assert len(registry) == EXPECTED_COUNT
    assert len({entry.id for entry in registry}) == EXPECTED_COUNT
    assert registry.pending == [], [e.id for e in registry.pending]


def test_subsystems_cover_the_whole_registry(registry):
    counts = registry.subsystems()
    assert sum(counts.values()) == EXPECTED_COUNT
    assert set(counts) == {
        "productivity",
        "perception",
        "memory-retrieval",
        "orchestration",
        "observability",
        "protocols",
        "governance",
    }


@pytest.mark.parametrize("field_name", ["id", "repo", "url", "purpose", "adapter"])
def test_rows_are_complete(registry, field_name):
    missing = [entry.id for entry in registry if not getattr(entry, field_name)]
    assert missing == []


def test_rows_declare_a_valid_tier_and_are_implemented(registry):
    problems = [
        (entry.id, entry.tier)
        for entry in registry
        if entry.tier not in VALID_TIERS or not entry.implemented
    ]
    assert problems == []


def test_every_adapter_resolves_to_a_real_class(registry):
    failures: list[str] = []
    for entry in registry:
        try:
            module = importlib.import_module(entry.module)
        except Exception as exc:  # noqa: BLE001 - reported below
            failures.append(f"{entry.id}: import {entry.module} failed: {exc}")
            continue
        cls = getattr(module, entry.class_name, None)
        if cls is None:
            failures.append(f"{entry.id}: {entry.module} has no {entry.class_name}")
        elif not (isinstance(cls, type) and issubclass(cls, IntegrationAdapter)):
            failures.append(f"{entry.id}: {entry.class_name} is not an IntegrationAdapter")
    assert failures == []


def test_required_env_vars_are_documented(root: Path, registry):
    text = (root / ".env.example").read_text(encoding="utf-8")
    documented = {
        line.split("=", 1)[0].strip()
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    required = {name for entry in registry for name in entry.requires}
    assert len(required) == 30
    assert required - documented == set()


def test_mcp_tool_names_are_unique(registry):
    seen: dict[str, str] = {}
    duplicates: list[str] = []
    for entry in registry:
        for tool in entry.mcp_tools:
            if tool in seen:
                duplicates.append(f"{tool} ({seen[tool]} and {entry.id})")
            seen[tool] = entry.id
    assert duplicates == []
