"""Governance guards: budget ceiling, kill switch, trust, PII, SQL, diffs, audit chain."""

from __future__ import annotations

import pytest

from harness.governance import Governance
from harness.governance.budget import BudgetMeter
from harness.governance.diff import DiffManager
from harness.governance.killswitch import KillSwitch
from harness.governance.redaction import PIIFilter
from harness.governance.sqlguard import SQLGuard
from harness.governance.trust import TrustEngine


def test_budget_ceiling_blocks_and_persists(tmp_path):
    meter = BudgetMeter(tmp_path / "budget.json", ceiling_usd=1.0)
    assert meter.check(0.5)[0] is True
    meter.record(0.6, "first call", model="gpt-4o-mini")
    assert meter.check(0.1)[0] is True
    meter.record(0.5, "second call")
    ok, detail = meter.check(0.01)
    assert ok is False
    assert "budget" in detail.lower()

    reloaded = BudgetMeter(tmp_path / "budget.json", ceiling_usd=1.0)
    state = reloaded.state()
    assert state.spent_usd == pytest.approx(1.1)
    assert state.remaining_usd == pytest.approx(0.0)
    assert state.pct_used == pytest.approx(100.0)


def test_budget_single_call_over_ceiling_is_refused(tmp_path):
    meter = BudgetMeter(tmp_path / "budget.json", ceiling_usd=0.25)
    ok, detail = meter.check(1.0)
    assert ok is False
    assert "ceiling" in detail.lower() or "budget" in detail.lower()


def test_kill_switch_pauses_and_resumes(tmp_path):
    switch = KillSwitch(tmp_path / "kill.json")
    assert switch.paused is False
    state = switch.pause("drill", actor="tester")
    assert state.paused is True
    assert KillSwitch(tmp_path / "kill.json").paused is True
    resumed = KillSwitch(tmp_path / "kill.json").resume(actor="tester")
    assert resumed.paused is False


def test_governance_gate_honours_kill_switch_and_trust(config):
    gov = Governance(config)
    ok, detail = gov.may_act("operator", "approve", "notify")
    assert ok is False  # fresh action class sits at "propose"
    assert "trust tier" in detail

    gov.trust.record("notify").tier = "act-freely"
    ok, _ = gov.may_act("operator", "approve", "notify")
    assert ok is True

    gov.set_paused(True, "test drill")
    ok, detail = gov.may_act("operator", "approve", "notify")
    assert ok is False
    assert "kill switch" in detail

    gov.set_paused(False)
    assert gov.may_act("operator", "approve", "notify")[0] is True
    _, deny = gov.may_act("viewer", "approve", "notify")
    assert "role" in deny


def test_trust_promotes_only_after_earned_approvals(tmp_path):
    engine = TrustEngine(tmp_path / "trust.json")
    assert engine.tier("cleanup") == "propose"
    assert engine.requires_approval("cleanup") is True
    record = engine.record("cleanup")
    record.approvals = 5
    for _ in range(5):
        record = engine.observe_success("cleanup")
    assert record.tier == "act-with-approval"
    assert engine.persisted_tier("cleanup") == "act-with-approval"


def test_pii_filter_redacts_and_scrubs():
    pii = PIIFilter()
    text = "mail krish@example.com or call +1 415 555 0132, key sk-abcdefghijklmnopqrstuvwx"
    report = pii.redact(text)
    assert report.clean is False
    assert "krish@example.com" not in report.text
    assert "[REDACTED:email]" in report.text
    assert "sk-abcdefghijklmnopqrstuvwx" not in report.text
    assert report.findings

    scrubbed, removed = pii.scrub_env({"API_KEY": "sk-abc", "SAFE": "plain", "EMAIL": "a@b.com"})
    assert removed == ["API_KEY"]
    assert "API_KEY" not in scrubbed
    assert scrubbed["SAFE"] == "plain"
    assert scrubbed["EMAIL"] == "a@b.com"


def test_sql_guard_blocks_writes_and_multiple_statements():
    guard = SQLGuard()
    assert guard.inspect("SELECT 1").allowed is True
    assert guard.inspect("SELECT * FROM memories WHERE id = 1").allowed is True
    blocked = guard.inspect("DELETE FROM memories")
    assert blocked.allowed is False
    assert guard.inspect("DROP TABLE memories").allowed is False
    assert guard.inspect("SELECT 1; DROP TABLE memories").allowed is False
    assert guard.inspect("SELECT * FROM x WHERE a='b' OR 1=1").allowed is False

    writer = SQLGuard(allow_write=True)
    assert writer.inspect("INSERT INTO logs(text) VALUES ('x')").allowed is True


def test_diff_manager_stages_applies_and_rolls_back(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "notes.md").write_text("before\n", encoding="utf-8")
    diffs = DiffManager(root, tmp_path / "state")

    change = diffs.stage("edit notes", {"notes.md": "after\n", "new/file.txt": "created\n"})
    assert "+after" in change.as_dict()["diff"]
    assert change.status == "pending"
    assert (root / "notes.md").read_text(encoding="utf-8") == "before\n"

    diffs.apply(change.id)
    assert (root / "notes.md").read_text(encoding="utf-8") == "after\n"
    assert (root / "new/file.txt").read_text(encoding="utf-8") == "created\n"

    diffs.rollback(change.id)
    assert (root / "notes.md").read_text(encoding="utf-8") == "before\n"
    assert not (root / "new/file.txt").exists()


def test_audit_chain_detects_tampering(config):
    gov = Governance(config)
    gov.audit.append("tester", "one", {"n": 1})
    gov.audit.append("tester", "two", {"n": 2})
    ok, detail = gov.audit.verify_chain()
    assert ok is True, detail

    lines = config.audit_file.read_text(encoding="utf-8").splitlines()
    lines[0] = lines[0].replace('"one"', '"tampered"')
    config.audit_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, detail = gov.audit.verify_chain()
    assert ok is False
    assert "mismatch" in detail.lower() or "broken" in detail.lower()
