"""Drift detection over integration health distributions.

Uses population stability index over categorical health states, which needs no external
service and gives a number that means something: PSI > 0.2 is a material shift.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any


def _distribution(rows: list[dict[str, Any]]) -> dict[str, float]:
    counts: dict[str, int] = {}
    for row in rows:
        status = str(row.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    total = sum(counts.values()) or 1
    return {state: count / total for state, count in counts.items()}


def psi(baseline: dict[str, float], current: dict[str, float]) -> float:
    states = set(baseline) | set(current)
    score = 0.0
    for state in states:
        expected = max(baseline.get(state, 0.0), 1e-4)
        actual = max(current.get(state, 0.0), 1e-4)
        score += (actual - expected) * math.log(actual / expected)
    return score


class DriftMonitor:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def observe(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        state = self._load()
        current = _distribution(rows)
        baseline = state.get("baseline")
        result: dict[str, Any] = {
            "current": current,
            "observed_at": time.time(),
            "baseline": baseline,
        }
        if baseline:
            score = psi(baseline, current)
            result["psi"] = round(score, 4)
            result["drift"] = (
                "severe" if score > 0.25 else "moderate" if score > 0.1 else "stable"
            )
        else:
            state["baseline"] = current
            result["psi"] = 0.0
            result["drift"] = "baseline-established"
        state["last"] = current
        state["observed_at"] = result["observed_at"]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        return result

    def reset(self) -> None:
        if self.path.is_file():
            self.path.unlink()
