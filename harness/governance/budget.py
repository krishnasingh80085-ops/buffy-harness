"""Daily cost ceiling meter.

Every model or tool call records its real cost here. The meter is a hard gate: when the
day's spend reaches the ceiling, `check()` refuses further spend so the Proactive loop
degrades to observe-only instead of quietly overspending.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


@dataclass(slots=True)
class BudgetEntry:
    ts: float
    amount_usd: float
    label: str
    model: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"ts": self.ts, "amount_usd": self.amount_usd, "label": self.label,
                "model": self.model}


@dataclass(slots=True)
class BudgetState:
    day: str
    ceiling_usd: float
    spent_usd: float = 0.0
    entries: list[dict[str, Any]] = field(default_factory=list)

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.ceiling_usd - self.spent_usd)

    @property
    def pct_used(self) -> float:
        if self.ceiling_usd <= 0:
            return 100.0
        return min(100.0, 100.0 * self.spent_usd / self.ceiling_usd)

    def as_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "ceiling_usd": round(self.ceiling_usd, 4),
            "spent_usd": round(self.spent_usd, 4),
            "remaining_usd": round(self.remaining_usd, 4),
            "pct_used": round(self.pct_used, 2),
            "exhausted": self.spent_usd >= self.ceiling_usd,
            "entries": self.entries[-50:],
        }


class BudgetMeter:
    def __init__(self, path: Path, ceiling_usd: float) -> None:
        self.path = Path(path)
        self.ceiling_usd = float(ceiling_usd)
        self._lock = threading.Lock()

    def _load(self) -> BudgetState:
        state = BudgetState(day=_today(), ceiling_usd=self.ceiling_usd)
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                raw = {}
            if raw.get("day") == state.day:
                state.spent_usd = float(raw.get("spent_usd", 0.0))
                state.entries = list(raw.get("entries") or [])
        return state

    def _save(self, state: BudgetState) -> None:
        state.ceiling_usd = self.ceiling_usd
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state.as_dict(), indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def state(self) -> BudgetState:
        with self._lock:
            return self._load()

    def check(self, amount_usd: float = 0.0) -> tuple[bool, str]:
        """True when `amount_usd` still fits under today's ceiling."""
        state = self._load()
        if state.spent_usd + amount_usd > state.ceiling_usd:
            return False, (
                f"budget exhausted: ${state.spent_usd:.4f} of ${state.ceiling_usd:.2f} used today"
            )
        return True, f"${state.remaining_usd:.4f} remaining of ${state.ceiling_usd:.2f}"

    def record(self, amount_usd: float, label: str, model: str = "") -> BudgetState:
        with self._lock:
            state = self._load()
            state.spent_usd += max(0.0, float(amount_usd))
            state.entries.append(
                BudgetEntry(time.time(), float(amount_usd), label, model).as_dict()
            )
            state.entries = state.entries[-500:]
            self._save(state)
            return state

    def reset(self) -> BudgetState:
        with self._lock:
            state = BudgetState(day=_today(), ceiling_usd=self.ceiling_usd)
            self._save(state)
            return state
