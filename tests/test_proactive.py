"""Approval queue: staged diffs, approve -> execute, reject, rollback, persistence."""

from __future__ import annotations

import asyncio

import pytest

from harness.core.adapters import AdapterResult, HealthState
from harness.core.supervisor import AdapterSupervisor
from harness.governance.diff import DiffManager
from harness.proactive.approvals import ApprovalQueue
from harness.proactive.sensors import IntegrationSensor


@pytest.fixture()
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "notes.md").write_text("before\n", encoding="utf-8")
    return root


@pytest.fixture()
def queue(workspace, tmp_path):
    diffs = DiffManager(workspace, tmp_path / "state")
    return ApprovalQueue(tmp_path / "state" / "approvals.json", diffs=diffs)


def test_propose_with_edits_stages_diff_without_touching_files(queue, workspace):
    proposal = queue.propose(
        title="Update notes",
        rationale="Keep the notes current",
        action_class="edit-file",
        edits={"notes.md": "before\nafter\n", "new/file.txt": "created\n"},
    )
    assert proposal.change_set_id
    assert "+after" in proposal.diff
    assert proposal.status == "pending"
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "before\n"
    assert not (workspace / "new" / "file.txt").exists()
    assert queue.counts() == {"pending": 1}


def test_approve_applies_staged_change_and_marks_executed(queue, workspace):
    proposal = queue.propose(
        title="Update notes",
        rationale="Keep the notes current",
        action_class="edit-file",
        edits={"notes.md": "rewritten\n"},
    )
    decided = asyncio.run(queue.decide(proposal.id, approve=True, actor="tester", note="ok"))

    assert decided.status == "executed"
    assert decided.actor == "tester"
    assert decided.decided_at is not None
    assert decided.result.startswith("applied change set")
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "rewritten\n"
    assert queue.counts() == {"executed": 1}


def test_approve_runs_registered_handler(queue):
    calls: list[str] = []

    async def handler(proposal) -> str:
        calls.append(proposal.id)
        return "notification queued"

    queue.register_handler("notify", handler)
    proposal = queue.propose(
        title="Notify operator",
        rationale="Something needs a human",
        action_class="notify",
    )
    decided = asyncio.run(queue.decide(proposal.id, approve=True))

    assert calls == [proposal.id]
    assert decided.status == "executed"
    assert decided.result == "notification queued"


def test_failing_handler_marks_failed_and_records_error(queue):
    async def handler(proposal) -> str:
        raise RuntimeError("mailbox unreachable")

    queue.register_handler("notify", handler)
    proposal = queue.propose(title="Notify", rationale="x", action_class="notify")
    decided = asyncio.run(queue.decide(proposal.id, approve=True))

    assert decided.status == "failed"
    assert "mailbox unreachable" in decided.result


def test_reject_never_executes(queue, workspace):
    proposal = queue.propose(
        title="Risky edit",
        rationale="Would change files",
        action_class="edit-file",
        edits={"notes.md": "danger\n"},
    )
    decided = asyncio.run(queue.decide(proposal.id, approve=False, note="not now"))

    assert decided.status == "rejected"
    assert decided.note == "not now"
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "before\n"


def test_double_decision_is_refused(queue):
    proposal = queue.propose(title="A", rationale="x", action_class="notify")
    asyncio.run(queue.decide(proposal.id, approve=False))
    with pytest.raises(ValueError):
        asyncio.run(queue.decide(proposal.id, approve=True))


def test_unknown_proposal_raises_keyerror(queue):
    with pytest.raises(KeyError):
        asyncio.run(queue.decide("p-does-not-exist", approve=True))
    with pytest.raises(KeyError):
        asyncio.run(queue.rollback("p-does-not-exist"))


def test_rollback_restores_files_and_deletes_created_ones(queue, workspace):
    proposal = queue.propose(
        title="Two-file change",
        rationale="x",
        action_class="edit-file",
        edits={"notes.md": "changed\n", "generated.txt": "new file\n"},
    )
    asyncio.run(queue.decide(proposal.id, approve=True))
    assert (workspace / "generated.txt").read_text(encoding="utf-8") == "new file\n"

    rolled = asyncio.run(queue.rollback(proposal.id, actor="tester"))

    assert rolled.status == "rolled-back"
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "before\n"
    assert not (workspace / "generated.txt").exists()


def test_queue_reloads_persisted_proposals(workspace, tmp_path):
    diffs = DiffManager(workspace, tmp_path / "state")
    path = tmp_path / "state" / "approvals.json"
    first = ApprovalQueue(path, diffs=diffs)
    proposal = first.propose(
        title="Persisted proposal",
        rationale="Should survive a restart",
        action_class="notify",
        severity="warn",
        payload={"id": "fastapi"},
    )
    asyncio.run(first.decide(proposal.id, approve=False, note="seen"))

    reloaded = ApprovalQueue(path, diffs=diffs)
    restored = reloaded.get(proposal.id)
    assert restored is not None
    assert restored.title == "Persisted proposal"
    assert restored.severity == "warn"
    assert restored.payload == {"id": "fastapi"}
    assert restored.status == "rejected"
    assert restored.note == "seen"
    assert len(reloaded.list()) == 1


def test_integration_sensor_runs_against_real_snapshot(config, registry, tmp_path):
    supervisor = AdapterSupervisor(config, registry=registry)
    supervisor._health["screenpipe"] = AdapterResult(
        ok=False, state=HealthState.DEGRADED, detail="probe timed out"
    )
    sensor = IntegrationSensor(supervisor, tmp_path / "integration_states.json")

    observations = asyncio.run(sensor.sense())

    keys = {obs.key for obs in observations}
    assert "integration-degraded:screenpipe" in keys
    degraded = next(o for o in observations if o.key == "integration-degraded:screenpipe")
    assert degraded.severity == "warn"
    assert "screenpipe" in degraded.title


def test_autonomy_cannot_execute_staged_file_changes(queue):
    proposal = queue.propose(
        title="Auto edit",
        rationale="x",
        action_class="edit-file",
        edits={"notes.md": "x\n"},
    )
    proposal.status = "approved"
    proposal.actor = "autonomy"

    with pytest.raises(PermissionError):
        asyncio.run(queue.execute(proposal))


def test_diff_list_ignores_backup_files(queue, workspace):
    proposal = queue.propose(
        title="Apply me",
        rationale="x",
        action_class="edit-file",
        edits={"notes.md": "changed\n"},
    )
    asyncio.run(queue.decide(proposal.id, approve=True))

    rows = queue.diffs.list()

    assert [row["id"] for row in rows] == [proposal.change_set_id]
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "changed\n"


def test_propose_with_edits_requires_diff_manager(tmp_path):
    bare = ApprovalQueue(tmp_path / "approvals.json")
    with pytest.raises(RuntimeError):
        bare.propose(title="x", rationale="y", action_class="z", edits={"a.txt": "b"})
