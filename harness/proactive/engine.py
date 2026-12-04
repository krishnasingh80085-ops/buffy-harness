"""The proactive loop: Sense -> Extract -> Prioritize -> Plan -> Gate -> Act -> Verify -> Learn.

One `tick()` runs all eight stages and returns exactly what happened at each stage. A stage
that is skipped says so with a reason; nothing is reported as acting when it only proposed.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.core.events import EventBus, bus as default_bus
from harness.proactive.approvals import ApprovalQueue, Proposal
from harness.proactive.sensors import (
    BudgetSensor, CalendarSensor, DiskSpaceSensor, InboxSensor, IntegrationSensor,
    Observation, Sensor, TimerSensor, WorkspaceSensor,
)
from harness.proactive.weights import PriorityModel

SENSOR_TIMEOUT = 20.0


@dataclass(slots=True)
class CycleResult:
    id: str
    started_at: float
    stages: dict[str, Any]
    observations: list[dict[str, Any]]
    proposals: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "started_at": self.started_at,
            "stages": self.stages,
            "observations": self.observations,
            "proposals": self.proposals,
        }


class ProactiveEngine:
    def __init__(
        self,
        config: Any,
        supervisor: Any,
        governance: Any,
        approvals: ApprovalQueue,
        memory: Any = None,
        event_bus: EventBus | None = None,
        sensors: list[Sensor] | None = None,
        priority: PriorityModel | None = None,
    ) -> None:
        self.config = config
        self.supervisor = supervisor
        self.governance = governance
        self.approvals = approvals
        self.memory = memory
        self.bus = event_bus or default_bus
        state_dir = Path(config.state_dir)
        self.state_dir = state_dir
        self.cooldown_path = state_dir / "proactive_seen.json"
        self.priority = priority or PriorityModel(
            state_dir / "weights.json",
            autonomy_weight=float(getattr(config, "autonomy_weight", 6.0)),
        )
        watch_paths = list(getattr(config, "watch_paths", []) or [config.workspace])
        self.sensors: list[Sensor] = sensors if sensors is not None else [
            TimerSensor(state_dir / "timers.json"),
            IntegrationSensor(supervisor, state_dir / "integration_states.json"),
            BudgetSensor(governance.budget),
            CalendarSensor(state_dir),
            InboxSensor(state_dir / "inbox", state_dir / "outbox"),
            DiskSpaceSensor(Path(config.workspace)),
            WorkspaceSensor([Path(path) for path in watch_paths]),
        ]
        self._lock = asyncio.Lock()

    # -- cooldowns -----------------------------------------------------
    def _seen(self) -> dict[str, float]:
        if not self.cooldown_path.is_file():
            return {}
        try:
            return json.loads(self.cooldown_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def _remember_seen(self, seen: dict[str, float]) -> None:
        now = time.time()
        kept = {k: v for k, v in seen.items() if now - v < 7 * 86400}
        self.cooldown_path.parent.mkdir(parents=True, exist_ok=True)
        self.cooldown_path.write_text(json.dumps(kept, indent=2), encoding="utf-8")

    # -- cycle ---------------------------------------------------------
    async def tick(self, dry_run: bool = True, force: bool = False) -> dict[str, Any]:
        async with self._lock:
            started = time.time()
            stages: dict[str, Any] = {}

            # 1. SENSE --------------------------------------------------
            sensed: list[Observation] = []
            per_sensor: dict[str, Any] = {}
            for sensor in self.sensors:
                began = time.perf_counter()
                try:
                    found = await asyncio.wait_for(sensor.sense(), timeout=SENSOR_TIMEOUT)
                    per_sensor[sensor.name] = {"count": len(found),
                                               "ms": round((time.perf_counter() - began) * 1000, 1)}
                    sensed.extend(found)
                except asyncio.TimeoutError:
                    per_sensor[sensor.name] = {"count": 0, "error": "timeout",
                                               "ms": round((time.perf_counter() - began) * 1000, 1)}
                except Exception as exc:  # noqa: BLE001 - one sensor may never break the loop
                    per_sensor[sensor.name] = {
                        "count": 0, "error": f"{type(exc).__name__}: {exc}",
                        "ms": round((time.perf_counter() - began) * 1000, 1),
                    }
            stages["sense"] = {"sensors": per_sensor, "observations": len(sensed)}

            # 2. EXTRACT ------------------------------------------------
            seen = self._seen()
            novel: list[Observation] = []
            suppressed = 0
            below_floor = 0
            now = time.time()
            for observation in sensed:
                # Score before the revisit check: the weight sets the cadence.
                text = f"{observation.title} {observation.detail}"
                current = self.priority.weight_for(
                    observation.key, category=observation.category, text=text, touch=False
                )
                window = 0 if force else self.priority.cadence_seconds(current)
                if now - seen.get(observation.key, 0.0) < window:
                    suppressed += 1
                    continue
                seen[observation.key] = now
                # Surviving its cadence is attention: count the touch and rescore.
                weight = self.priority.weight_for(
                    observation.key, category=observation.category, text=text, touch=True
                )
                observation.weight = weight
                observation.category = self.priority.category_of(observation.key)
                if self.priority.decision(weight) == "skip":
                    below_floor += 1
                    continue
                novel.append(observation)
            self._remember_seen(seen)
            self.priority.flush()
            stages["extract"] = {
                "novel": len(novel),
                "suppressed": suppressed,
                "below_weight_floor": below_floor,
            }

            # 3. PRIORITIZE ---------------------------------------------
            novel.sort(key=lambda o: (o.weight, o.title), reverse=True)
            stages["prioritize"] = {
                "autonomy_weight": self.priority.autonomy_weight,
                "order": [
                    {
                        "key": o.key,
                        "category": o.category,
                        "severity": o.severity,
                        "weight": o.weight,
                        "decision": self.priority.decision(o.weight, o.category),
                    }
                    for o in novel
                ],
            }

            # 4. PLAN ---------------------------------------------------
            existing = {
                (p.get("payload") or {}).get("key")
                for p in self.approvals.list(limit=500)
                if p.get("status") in ("pending", "approved")
            }
            planned: list[Proposal] = []
            for observation in novel:
                if observation.key in existing:
                    continue
                proposal = self.approvals.propose(
                    title=observation.title,
                    rationale=observation.detail,
                    action_class=observation.action_class,
                    source=observation.source,
                    severity=observation.severity,
                    edits=observation.edits,
                    payload={
                        "key": observation.key,
                        "weight": observation.weight,
                        "category": observation.category,
                        **observation.payload,
                    },
                )
                planned.append(proposal)
            stages["plan"] = {"proposals": [p.id for p in planned]}
            for proposal in planned:
                self.bus.publish(
                    "proactive.proposal",
                    {
                        "id": proposal.id,
                        "title": proposal.title,
                        "severity": proposal.severity,
                        "action_class": proposal.action_class,
                        "has_diff": bool(proposal.diff),
                        "weight": proposal.payload.get("weight", 0),
                        "category": proposal.payload.get("category", ""),
                        "autonomous": self.priority.decision(
                            float(proposal.payload.get("weight", 0) or 0),
                            str(proposal.payload.get("category", "")),
                        ) == "autonomous",
                    },
                    source="proactive",
                    severity="warn" if proposal.severity in ("warn", "critical") else "info",
                )

            # 5. GATE ---------------------------------------------------
            paused_state = self.governance.kill_switch.read()
            budget_state = self.governance.budget.state()
            over_budget = (
                budget_state.ceiling_usd > 0
                and budget_state.spent_usd >= budget_state.ceiling_usd
            )
            gate = {
                "kill_switch": paused_state.as_dict(),
                "budget": budget_state.as_dict(),
                "acting_allowed": not paused_state.paused and not over_budget and not dry_run,
                "autonomy_weight": self.priority.autonomy_weight,
                "autonomous": [
                    p.id for p in planned
                    if not p.change_set_id
                    and self.priority.decision(
                        float(p.payload.get("weight", 0) or 0),
                        str(p.payload.get("category", "")),
                    ) == "autonomous"
                ],
                # Staged edits always need a human, whatever the weight says.
                "file_changes_need_approval": [p.id for p in planned if p.change_set_id],
                "reason": "dry-run requested" if dry_run else (
                    "paused" if paused_state.paused else
                    "budget exhausted" if over_budget else "open"
                ),
            }
            stages["gate"] = gate

            # 6. ACT ----------------------------------------------------
            acted: list[dict[str, Any]] = []
            awaiting: list[dict[str, Any]] = []
            if gate["acting_allowed"]:
                for proposal in planned:
                    weight = float(proposal.payload.get("weight", 0) or 0)
                    category = str(proposal.payload.get("category", ""))
                    if self.priority.decision(weight, category) == "autonomous":
                        if proposal.change_set_id:
                            # Applying file changes is never autonomous, even at
                            # weight 10: the operator sees the diff and approves.
                            awaiting.append({
                                "id": proposal.id,
                                "reason": "staged file changes require approval",
                            })
                            continue
                        # Weight is the operator's standing grant of autonomy; the
                        # kill switch, RBAC and budget still gate it.
                        allowed, why = self.governance.may_act_autonomously(
                            proposal.action_class
                        )
                        if not allowed:
                            awaiting.append({"id": proposal.id, "reason": why})
                            continue
                        proposal.status = "approved"
                        proposal.actor = "autonomy"
                        proposal.note = (
                            f"weight {weight:.1f} >= {self.priority.autonomy_weight:g}"
                        )
                        executed = await self.approvals.execute(proposal)
                        acted.append({"id": executed.id, "status": executed.status,
                                      "result": executed.result, "autonomous": True,
                                      "weight": weight})
                    elif not self.governance.trust.requires_approval(proposal.action_class):
                        executed = await self.approvals.execute(proposal)
                        acted.append({"id": executed.id, "status": executed.status,
                                      "result": executed.result, "autonomous": False,
                                      "weight": weight})
                    else:
                        awaiting.append({
                            "id": proposal.id,
                            "reason": f"weight {weight:.1f} below the autonomy threshold",
                        })
            stages["act"] = {
                "executed": acted,
                "count": len(acted),
                "awaiting_approval": awaiting,
            }

            # 7. VERIFY -------------------------------------------------
            verified = []
            for proposal in planned:
                if proposal.status == "executed" and proposal.change_set_id:
                    change_set = self.governance.diffs.get(proposal.change_set_id)
                    verified.append({
                        "id": proposal.id,
                        "change_set": proposal.change_set_id,
                        "applied": bool(change_set and change_set.applied_at),
                    })
            stages["verify"] = {"checked": verified}

            # 8. LEARN --------------------------------------------------
            learned = 0
            if self.memory is not None:
                for observation in novel[:20]:
                    try:
                        self.memory.remember(
                            f"{observation.title}: {observation.detail}",
                            kind="observation",
                            tags=[observation.source, observation.severity],
                        )
                        learned += 1
                    except Exception:  # noqa: BLE001 - memory failure must not stop the loop
                        break
            stages["learn"] = {"stored": learned}

            result = CycleResult(
                id=f"cyc-{int(started * 1000)}",
                started_at=started,
                stages=stages,
                observations=[
                    {"key": o.key, "title": o.title, "severity": o.severity,
                     "source": o.source, "detail": o.detail,
                     "category": o.category, "weight": o.weight}
                    for o in novel
                ],
                proposals=[p.as_dict() for p in planned],
            ).as_dict()
            result["duration_ms"] = round((time.time() - started) * 1000, 1)
            self.bus.publish(
                "proactive.cycle",
                {
                    "id": result["id"],
                    "observations": len(novel),
                    "proposals": len(planned),
                    "acted": len(acted),
                    "dry_run": dry_run,
                    "duration_ms": result["duration_ms"],
                },
                source="proactive",
            )
            return result

    # -- bridge helper -------------------------------------------------
    def approvals_tool(self, args: dict[str, Any]) -> dict[str, Any]:
        op = str(args.get("op", "list"))
        if op == "list":
            return {"ok": True, "result": self.approvals.list(limit=100),
                    "counts": self.approvals.counts()}
        proposal_id = str(args.get("id", ""))
        if not proposal_id:
            return {"ok": False, "error": "id is required for approve/reject"}
        proposal = self.approvals.get(proposal_id)
        if proposal is None:
            return {"ok": False, "error": f"unknown proposal {proposal_id}"}
        approve = op == "approve"
        actor = str(args.get("actor", "agent"))
        loop = asyncio.get_event_loop()
        if loop.is_running():
            task = loop.create_task(self.approvals.decide(proposal_id, approve, actor))
            task.add_done_callback(lambda _t: None)
            return {"ok": True, "queued": proposal_id, "approve": approve}
        decided = loop.run_until_complete(self.approvals.decide(proposal_id, approve, actor))
        return {"ok": True, "result": decided.as_dict()}
