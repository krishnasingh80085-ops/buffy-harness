"""Attention weights: classification, frequency, decay, autonomy and engine wiring."""

from __future__ import annotations

import asyncio
import time

from harness.governance import Governance
from harness.proactive.approvals import ApprovalQueue
from harness.proactive.engine import ProactiveEngine
from harness.proactive.sensors import Observation
from harness.proactive.weights import PriorityModel, classify_text


def test_user_examples_classify_to_the_expected_categories():
    assert classify_text("Invoice: electricity payment due Friday") == "bills"
    assert classify_text("Limited time sale, 50% off — unsubscribe here") == "marketing"
    assert classify_text("Quick call about our services this week") == "sales"
    assert classify_text("GitHub pull request #12 needs review") == "work"
    # Unrecognised text is never treated as work: no autonomy by accident.
    assert classify_text("just a note to self") == "unknown"


def test_unknown_defaults_low_and_waits_for_approval(tmp_path):
    model = PriorityModel(tmp_path / "weights.json")

    assert model.classify("something entirely unremarkable") == "unknown"
    assert model.weight_for(
        "note", text="something entirely unremarkable", touch=False
    ) == 2.0
    assert model.decision(2.0) == "propose"


def test_bill_wins_over_its_unsubscribe_footer():
    assert classify_text("Your bill is ready, unsubscribe here") == "bills"


def test_base_weights_match_the_requested_scale(tmp_path):
    model = PriorityModel(tmp_path / "weights.json")

    assert model.weight_for("bill", category="bills", touch=False) == 10.0
    assert model.weight_for("sales", category="sales", touch=False) == 1.0
    assert model.weight_for("promo", category="marketing", touch=False) == 0.0


def test_decision_thresholds(tmp_path):
    model = PriorityModel(tmp_path / "weights.json", autonomy_weight=6.0)

    assert model.decision(0.0, "work") == "skip"
    assert model.decision(1.0, "work") == "propose"
    assert model.decision(6.0, "work") == "autonomous"
    assert model.decision(10.0, "work") == "autonomous"
    assert model.decision(10.0, "bills") == "autonomous"
    # High weight without a real signal is still not autonomy.
    assert model.decision(10.0, "unknown") == "propose"
    assert model.decision(10.0, "sales") == "propose"
    assert model.decision(10.0, "inbox") == "propose"
    assert model.decision(10.0) == "propose"


def test_unknown_cannot_climb_into_autonomy(tmp_path):
    model = PriorityModel(tmp_path / "weights.json", touch_window_s=0)

    weight = 0.0
    for _ in range(60):
        weight = model.weight_for("note:noise", category="unknown")

    assert weight >= model.autonomy_weight, "attention did accumulate"
    assert model.decision(weight, "unknown") == "propose"
    row = next(r for r in model.snapshot()["rows"] if r["key"] == "note:noise")
    assert row["decision"] == "propose"
    assert row["autonomy_eligible"] is False


def test_repeated_attention_raises_weight(tmp_path):
    model = PriorityModel(tmp_path / "weights.json", touch_window_s=0)

    first = model.weight_for("repo:app", category="work")
    for _ in range(12):
        last = model.weight_for("repo:app")

    assert first == 7.0
    assert last > first
    assert last <= 10.0


def test_weight_decays_when_quiet_but_keeps_its_category_floor(tmp_path):
    model = PriorityModel(tmp_path / "weights.json", touch_window_s=0)
    for _ in range(12):
        model.weight_for("repo:app", category="work")
    entry = model._entry("repo:app")

    fresh = model.score(entry)
    stale = model.score(entry, now=time.time() + 14 * 86400)

    assert stale < fresh
    assert stale >= 7.0


def test_engagement_moves_weight_both_ways(tmp_path):
    model = PriorityModel(tmp_path / "weights.json")
    model.weight_for("mail:x", category="inbox", touch=False)
    baseline = model.weight_for("mail:x", touch=False)
    assert baseline == 3.0

    for _ in range(4):
        model.engage("mail:x", approved=True)
    approved = model.weight_for("mail:x", touch=False)
    assert approved > baseline

    for _ in range(4):
        model.engage("mail:x", approved=False)
    assert model.weight_for("mail:x", touch=False) < approved


def test_cadence_follows_weight(tmp_path):
    model = PriorityModel(tmp_path / "weights.json", autonomy_weight=6.0)

    assert model.cadence_seconds(10.0) == 1800.0
    assert model.cadence_seconds(7.0) == 3600.0
    assert model.cadence_seconds(3.0) == 10800.0
    assert model.cadence_seconds(1.0) == 21600.0


def test_snapshot_orders_by_weight(tmp_path):
    model = PriorityModel(tmp_path / "weights.json")
    model.weight_for("bill:electricity", category="bills")
    model.weight_for("promo:sale", category="marketing")

    snapshot = model.snapshot()

    assert snapshot["rows"][0]["key"] == "bill:electricity"
    assert snapshot["rows"][0]["decision"] == "autonomous"
    assert snapshot["rows"][-1]["weight"] == 0.0
    assert snapshot["autonomy_weight"] == 6.0


def test_weights_persist_across_instances(tmp_path):
    path = tmp_path / "weights.json"
    first = PriorityModel(path, touch_window_s=0)
    for _ in range(6):
        first.weight_for("repo:app", category="work", text="github pull request")

    second = PriorityModel(path)

    assert second.weight_for("repo:app", touch=False) > 7.0
    assert second.category_of("repo:app") == "work"


class _Sensor:
    def __init__(self, observations: list[Observation]) -> None:
        self.name = "fake"
        self._observations = observations

    async def sense(self) -> list[Observation]:
        return list(self._observations)


def _engine(config, sensors, autonomy_weight: float = 6.0, priority=None):
    governance = Governance(config)
    approvals = ApprovalQueue(
        config.approvals_file, diffs=governance.diffs, audit=governance.audit
    )
    executed: list[str] = []

    async def handler(proposal) -> str:
        executed.append(proposal.id)
        return "queued"

    approvals.register_handler("notify", handler)
    priority = priority or PriorityModel(
        config.state_dir / "weights.json", autonomy_weight=autonomy_weight
    )
    engine = ProactiveEngine(
        config,
        supervisor=None,
        governance=governance,
        approvals=approvals,
        sensors=sensors,
        priority=priority,
    )
    return engine, executed


def test_marketing_is_dropped_and_bills_act_autonomously(config):
    observations = [
        Observation(
            key="mail:promo",
            title="Flash sale 50% off",
            detail="unsubscribe here",
            severity="notice",
            action_class="notify",
            category="marketing",
        ),
        Observation(
            key="bill:power",
            title="Electricity invoice",
            detail="payment due Friday",
            severity="notice",
            action_class="notify",
            category="bills",
        ),
    ]
    engine, executed = _engine(config, [_Sensor(observations)])

    result = asyncio.run(engine.tick(dry_run=False))

    titles = [proposal["title"] for proposal in result["proposals"]]
    assert "Electricity invoice" in titles
    assert "Flash sale 50% off" not in titles
    assert result["stages"]["extract"]["below_weight_floor"] == 1
    assert executed, "the bill should execute without asking"
    acted = result["stages"]["act"]["executed"]
    assert acted and acted[0]["autonomous"] is True
    assert result["stages"]["act"]["awaiting_approval"] == []


def test_unknown_text_is_not_autonomous(config):
    observations = [
        Observation(
            key="inbox:mystery",
            title="Something",
            detail="entirely unremarkable",
            severity="info",
            action_class="notify",
        )
    ]
    engine, executed = _engine(config, [_Sensor(observations)])

    result = asyncio.run(engine.tick(dry_run=False))

    assert result["proposals"]
    assert result["proposals"][0]["payload"]["category"] == "unknown"
    assert result["proposals"][0]["payload"]["weight"] == 2.0
    assert executed == []
    assert result["stages"]["act"]["awaiting_approval"]


def test_repeated_unknown_still_waits_for_approval(config):
    priority = PriorityModel(config.state_dir / "weights.json", touch_window_s=0)
    for _ in range(60):
        priority.weight_for("inbox:mystery", category="unknown")
    observations = [
        Observation(
            key="inbox:mystery",
            title="Something",
            detail="entirely unremarkable",
            severity="info",
            action_class="notify",
        )
    ]
    engine, executed = _engine(config, [_Sensor(observations)], priority=priority)

    result = asyncio.run(engine.tick(dry_run=False))

    proposal = result["proposals"][0]
    assert proposal["payload"]["category"] == "unknown"
    assert proposal["payload"]["weight"] >= 6.0, "weight still reflects attention"
    assert executed == []
    act = result["stages"]["act"]
    assert act["executed"] == []
    assert act["awaiting_approval"]
    assert result["stages"]["gate"]["autonomous"] == []


def test_high_weight_file_change_still_requires_approval(config):
    observations = [
        Observation(
            key="bill:power",
            title="Electricity invoice",
            detail="payment due Friday",
            severity="notice",
            action_class="edit-file",
            category="bills",
            edits={"note.md": "paid\n"},
        )
    ]
    engine, executed = _engine(config, [_Sensor(observations)])

    result = asyncio.run(engine.tick(dry_run=False))

    assert result["proposals"], "the bill is still proposed"
    assert result["proposals"][0]["payload"]["weight"] == 10.0
    assert executed == []
    act = result["stages"]["act"]
    assert act["executed"] == []
    assert act["awaiting_approval"][0]["reason"] == "staged file changes require approval"
    assert result["stages"]["gate"]["file_changes_need_approval"]


def test_low_weight_item_waits_for_approval(config):
    observations = [
        Observation(
            key="mail:hello",
            title="Hello",
            detail="just a note",
            severity="info",
            action_class="notify",
            category="inbox",
        )
    ]
    engine, executed = _engine(config, [_Sensor(observations)])

    result = asyncio.run(engine.tick(dry_run=False))

    assert result["proposals"]
    assert executed == []
    assert result["stages"]["act"]["awaiting_approval"]


def test_second_tick_suppresses_the_same_high_weight_item(config):
    observations = [
        Observation(
            key="bill:power",
            title="Electricity invoice",
            detail="payment due Friday",
            severity="notice",
            action_class="notify",
            category="bills",
        )
    ]
    engine, _ = _engine(config, [_Sensor(observations)])

    first = asyncio.run(engine.tick(dry_run=False))
    second = asyncio.run(engine.tick(dry_run=False))

    assert first["proposals"]
    assert second["proposals"] == []
    assert second["stages"]["extract"]["suppressed"] == 1
