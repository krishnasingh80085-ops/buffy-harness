"""Progressive trust tiers for autonomous actions.

An action class starts at the lowest tier and earns autonomy from observed successes.
This is the local, always-available counterpart to the OPA adapter: the same decisions
are expressible as Rego, but the harness never depends on OPA being reachable to stay safe.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TIERS = ("observe", "propose", "act-with-approval", "act-freely")


@dataclass(slots=True)
class TrustRecord:
    action_class: str
    tier: str = "propose"
    approvals: int = 0
    rejections: int = 0
    successes: int = 0
    failures: int = 0

    @property
    def score(self) -> float:
        total = self.successes + self.failures
        return self.successes / total if total else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "action_class": self.action_class,
            "tier": self.tier,
            "approvals": self.approvals,
            "rejections": self.rejections,
            "successes": self.successes,
            "failures": self.failures,
            "score": round(self.score, 3),
        }


@dataclass(slots=True)
class TrustPolicy:
    promote_after: int = 5
    promote_score: float = 0.9
    demote_score: float = 0.5
    demote_after: int = 2
    records: dict[str, TrustRecord] = field(default_factory=dict)


class TrustEngine:
    def __init__(self, path: Path, policy: TrustPolicy | None = None) -> None:
        self.path = Path(path)
        self.policy = policy or TrustPolicy()
        self._lock = threading.Lock()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for action_class, row in (raw.get("records") or {}).items():
            self.policy.records[action_class] = TrustRecord(
                action_class=action_class,
                tier=str(row.get("tier", "propose")),
                approvals=int(row.get("approvals", 0)),
                rejections=int(row.get("rejections", 0)),
                successes=int(row.get("successes", 0)),
                failures=int(row.get("failures", 0)),
            )

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"records": {k: v.as_dict() for k, v in self.policy.records.items()}}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def record(self, action_class: str) -> TrustRecord:
        self._load()
        return self.policy.records.setdefault(action_class, TrustRecord(action_class))

    def tier(self, action_class: str) -> str:
        return self.record(action_class).tier

    def requires_approval(self, action_class: str) -> bool:
        return self.tier(action_class) in ("propose", "act-with-approval")

    def persisted_tier(self, action_class: str) -> str:
        """Tier as stored on disk, bypassing any unflushed in-memory state."""
        self._load()
        rec = self.policy.records.get(action_class)
        return rec.tier if rec else "propose"

    def observe_success(self, action_class: str) -> TrustRecord:
        with self._lock:
            rec = self.record(action_class)
            rec.successes += 1
            # Each promotion must be earned by its own window of approved successes.
            if (
                rec.approvals >= self.policy.promote_after
                and rec.score >= self.policy.promote_score
            ):
                index = TIERS.index(rec.tier)
                if index < len(TIERS) - 1:
                    rec.tier = TIERS[index + 1]
                    rec.approvals = 0
            self._save()
            return rec

    def observe_failure(self, action_class: str) -> TrustRecord:
        with self._lock:
            rec = self.record(action_class)
            rec.failures += 1
            if rec.failures >= self.policy.demote_after and rec.score < self.policy.demote_score:
                index = TIERS.index(rec.tier)
                if index > 0:
                    rec.tier = TIERS[index - 1]
            self._save()
            return rec

    def snapshot(self) -> list[dict[str, Any]]:
        self._load()
        return [rec.as_dict() for rec in self.policy.records.values()]
