"""Unified memory facade: FTS recall, forget, profile round-trip, stats."""

from __future__ import annotations

import pytest

from harness.memory import UnifiedMemory


@pytest.fixture()
def memory(tmp_path):
    return UnifiedMemory(tmp_path / "memory.db")


def test_remember_and_recall_uses_fts(memory):
    deploy = memory.remember("Deploy the harness on loopback only", kind="note",
                             tags=["ops", "ops", "network"])
    memory.remember("Unrelated shopping list", kind="note", tags=["misc"])

    hits = memory.recall("loopback")
    assert [hit.id for hit in hits] == [deploy]
    assert hits[0].kind == "note"
    assert hits[0].tags == ["network", "ops"]  # deduplicated and sorted on write

    # Multiple whitespace-separated tokens are OR-ed, not treated as one phrase.
    assert {hit.id for hit in memory.recall("loopback shopping")} == {deploy, 2}
    assert memory.recall("loopback", kind="profile") == []


def test_recall_without_query_returns_recent(memory):
    memory.remember("first", kind="note")
    memory.remember("second", kind="note")
    assert [hit.text for hit in memory.recall("   ")] == ["second", "first"]


def test_remember_rejects_empty_text(memory):
    with pytest.raises(ValueError):
        memory.remember("   ")


def test_forget_removes_from_fts_index(memory):
    memory_id = memory.remember("ephemeral secret fact", kind="note")
    assert memory.forget(memory_id) is True
    assert memory.forget(memory_id) is False
    assert memory.recall("ephemeral") == []
    assert memory.stats()["total"] == 0


def test_profile_round_trip_and_unknown_profile(memory):
    memory.upsert_profile("krish", {"timezone": "Asia/Kolkata", "stack": ["python", "ts"]})
    assert memory.profile("krish") == {"timezone": "Asia/Kolkata", "stack": ["python", "ts"]}
    assert memory.profile("nobody") is None
    assert memory.stats()["kinds"]["profile"] == 1

    # A later write for the same profile wins: newest profile record is returned.
    memory.upsert_profile("krish", {"timezone": "UTC"})
    assert memory.profile("krish") == {"timezone": "UTC"}


def test_stats_reports_db_path_and_kind_counts(memory):
    memory.remember("a", kind="note")
    memory.remember("b", kind="note")
    memory.remember("c", kind="dossier")
    stats = memory.stats()
    assert stats["total"] == 3
    assert stats["kinds"] == {"note": 2, "dossier": 1}
    assert stats["db"].endswith("memory.db")


def test_memory_survives_reopen(tmp_path):
    path = tmp_path / "memory.db"
    UnifiedMemory(path).remember("durable fact about redeploy cadence", kind="note")
    reopened = UnifiedMemory(path)
    assert [hit.text for hit in reopened.recall("cadence")] == [
        "durable fact about redeploy cadence"
    ]
