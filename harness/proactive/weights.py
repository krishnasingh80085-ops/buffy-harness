"""Attention weights for the proactive loop.

Every observation gets a weight from 0 to 10. The weight decides three things:

* **whether it is worth acting on at all** — marketing mail (weight 0) is dropped,
  a cold sales email (weight 1) is low priority, a bill (weight 10) always matters;
* **whether the agent acts on its own or asks** — at or above the autonomy threshold
  the loop executes the action itself instead of filing an approval request;
* **how often it comes back** — high-weight items are revisited within the hour,
  low-weight ones at most a few times a day.

Base weights come from the category (bills 10, security 9, work 7, ...). Unrecognised
text is ``unknown`` at 2, never ``work``: only a real work signal is allowed to reach
the autonomous tier by default, and any action that applies file changes always needs
a human approval regardless of weight.
counts as a touch, repeated touches raise its weight (diminishing returns), and
approving or rejecting similar items nudges it up or down. Boost decays when an item
goes quiet, so stale interests fade without losing their category floor.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Base weights. 10 is the ceiling: a bill is always maximally important, and
# repeated attention on a work item can lift it to the same ceiling.
CATEGORY_WEIGHTS: dict[str, float] = {
    "bills": 10.0,
    "security": 9.0,
    "work": 7.0,
    "calendar": 5.0,
    "integration": 4.0,
    "inbox": 3.0,
    "maintenance": 2.0,
    "sales": 1.0,
    "newsletter": 1.0,
    "unknown": 2.0,
    "marketing": 0.0,
}
# Anything the classifier cannot tie to a real signal is low-weight and needs approval.
# Only an explicit work signal (repo, commit, issue, ...) earns the autonomous tier.
DEFAULT_CATEGORY = "unknown"
MAX_WEIGHT = 10.0
# Only these categories may ever reach the autonomy tier. Attention can raise any
# item's weight, but an unknown/sales/inbox item that has merely been seen many
# times does not become a real work signal, so it stays at the approval tier.
AUTONOMOUS_CATEGORIES = frozenset({"bills", "security", "work"})
FREQ_STEP = 1.5  # weight added per doubling of touches
FREQ_CAP = 6.0  # frequency can add at most this much
ENGAGEMENT_CAP = 3.0

# Checked in order. Bills first: a real invoice often carries an "unsubscribe"
# footer, and that must not demote it to marketing.
_CATEGORY_SIGNALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "bills",
        (
            "invoice", "amount due", "payment due", "due date", "bill", "billing",
            "statement", "receipt", "tax return", "autopay", "overdue", "renewal",
            "subscription payment",
        ),
    ),
    (
        "security",
        (
            "security alert", "unauthorized", "breach", "password reset", "2fa",
            "suspicious login", "vulnerability", "cve-",
        ),
    ),
    (
        "work",
        (
            "github", "pull request", "merge request", "commit", "repository", "repo",
            "issue #", "deploy", "build failed", "code review", "ci failed", "todo",
        ),
    ),
    ("calendar", ("meeting", "calendar", "invite", "appointment", "rsvp")),
    (
        "marketing",
        (
            "unsubscribe", "% off", "discount", "promo", "limited time", "buy now",
            "sponsored", "newsletter", "flash sale", "sale ends", "special offer",
            "black friday", "clearance",
        ),
    ),
    (
        "sales",
        (
            "our services", "quick call", "book a demo", "pricing", "partnership",
            "solution for", "cold outreach", "following up on my email",
        ),
    ),
)


def classify_text(text: str) -> str:
    """Map free text to one of the weight categories (defaults to ``work``)."""
    haystack = (text or "").lower()
    if not haystack.strip():
        return DEFAULT_CATEGORY
    for category, signals in _CATEGORY_SIGNALS:
        if any(signal in haystack for signal in signals):
            return category
    return DEFAULT_CATEGORY


@dataclass(slots=True)
class WeightEntry:
    key: str
    category: str = ""
    touches: int = 0
    approvals: int = 0
    rejections: int = 0
    last_seen: float = 0.0
    last_touch: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "category": self.category,
            "touches": self.touches,
            "approvals": self.approvals,
            "rejections": self.rejections,
            "last_seen": self.last_seen,
            "last_touch": self.last_touch,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WeightEntry":
        return cls(
            key=str(raw.get("key", "")),
            category=str(raw.get("category", "")),
            touches=int(raw.get("touches", 0) or 0),
            approvals=int(raw.get("approvals", 0) or 0),
            rejections=int(raw.get("rejections", 0) or 0),
            last_seen=float(raw.get("last_seen", 0) or 0),
            last_touch=float(raw.get("last_touch", 0) or 0),
        )


class PriorityModel:
    """Persistent attention model shared by the engine, the UI and the API."""

    def __init__(
        self,
        path: Path,
        *,
        autonomy_weight: float = 6.0,
        propose_floor: float = 1.0,
        touch_window_s: float = 900.0,
        decay_days: float = 7.0,
        limit: int = 500,
    ) -> None:
        self.path = Path(path)
        self.autonomy_weight = float(autonomy_weight)
        self.propose_floor = float(propose_floor)
        self.touch_window_s = float(touch_window_s)
        self.decay_days = max(0.1, float(decay_days))
        self.limit = max(20, int(limit))
        self._entries: dict[str, WeightEntry] = {}
        self._stamp: tuple[int, int] | None = None
        self._loaded = False
        self._last_save = 0.0

    # -- persistence ----------------------------------------------------
    def _stat(self) -> tuple[int, int] | None:
        try:
            info = self.path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _load(self, force: bool = False) -> None:
        stamp = self._stat()
        if not force and self._loaded and stamp == self._stamp:
            return
        self._stamp = stamp
        self._loaded = True
        if stamp is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for item in raw.get("entries", []):
            entry = WeightEntry.from_dict(item)
            if entry.key:
                self._entries.setdefault(entry.key, entry)

    def flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        entries = sorted(self._entries.values(), key=self.score, reverse=True)[: self.limit]
        payload = {"entries": [entry.as_dict() for entry in entries]}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        self._last_save = time.time()
        self._stamp = self._stat()

    def _save(self, min_interval: float = 1.0) -> None:
        now = time.time()
        if now - self._last_save >= min_interval:
            self.flush()

    def _entry(self, key: str) -> WeightEntry:
        self._load()
        return self._entries.setdefault(key, WeightEntry(key=key))

    # -- scoring --------------------------------------------------------
    def score(self, entry: WeightEntry, now: float | None = None) -> float:
        now = time.time() if now is None else now
        base = CATEGORY_WEIGHTS.get(
            entry.category or DEFAULT_CATEGORY, CATEGORY_WEIGHTS[DEFAULT_CATEGORY]
        )
        if base <= 0.0:
            return 0.0
        frequency = min(FREQ_CAP, FREQ_STEP * math.log2(1 + max(0, entry.touches)))
        engagement = max(
            -ENGAGEMENT_CAP,
            min(ENGAGEMENT_CAP, 0.5 * entry.approvals - 0.5 * entry.rejections),
        )
        idle_days = max(0.0, (now - (entry.last_seen or now)) / 86400.0)
        decay = 0.5 ** (idle_days / self.decay_days)
        return round(min(MAX_WEIGHT, max(0.0, base + (frequency + engagement) * decay)), 2)

    def classify(self, text: str) -> str:
        return classify_text(text)

    def category_of(self, key: str) -> str:
        entry = self._entry(key)
        return entry.category or DEFAULT_CATEGORY

    def weight_for(
        self,
        key: str,
        *,
        category: str = "",
        text: str = "",
        touch: bool = True,
    ) -> float:
        now = time.time()
        entry = self._entry(key)
        if category:
            entry.category = category
        elif not entry.category:
            entry.category = classify_text(text or key)
        entry.last_seen = now
        if touch:
            if entry.last_touch == 0.0:
                # First sight establishes the baseline; it is not attention yet.
                entry.last_touch = now
            elif now - entry.last_touch >= self.touch_window_s:
                entry.touches += 1
                entry.last_touch = now
                self._save()
        return self.score(entry, now)

    def decision(self, weight: float, category: str = "") -> str:
        """``skip`` (not worth it), ``propose`` (ask) or ``autonomous`` (act).

        Autonomy needs both a high weight *and* a category that is a real signal.
        A missing or unrecognised category can never be autonomous, so repeated
        touches cannot promote noise into unsupervised action.
        """
        if weight < self.propose_floor:
            return "skip"
        if weight >= self.autonomy_weight and category in AUTONOMOUS_CATEGORIES:
            return "autonomous"
        return "propose"

    def cadence_seconds(self, weight: float) -> float:
        """How soon a topic may resurface. High weight means several times a day."""
        if weight >= 9.0:
            return 1800.0
        if weight >= self.autonomy_weight:
            return 3600.0
        if weight >= 3.0:
            return 3 * 3600.0
        return 6 * 3600.0

    def engage(self, key: str, *, approved: bool) -> float:
        """Record an operator decision on an item key and return its new weight."""
        entry = self._entry(key)
        if approved:
            entry.approvals += 1
        else:
            entry.rejections += 1
        entry.last_seen = time.time()
        self.flush()
        return self.score(entry)

    # -- views ----------------------------------------------------------
    def snapshot(self, limit: int = 20) -> dict[str, Any]:
        self._load()
        now = time.time()
        rows = [
            {
                "key": entry.key,
                "category": entry.category or DEFAULT_CATEGORY,
                "weight": self.score(entry, now),
                "touches": entry.touches,
                "approvals": entry.approvals,
                "rejections": entry.rejections,
                "decision": self.decision(
                    self.score(entry, now), entry.category or DEFAULT_CATEGORY
                ),
                "autonomy_eligible": (entry.category or DEFAULT_CATEGORY)
                in AUTONOMOUS_CATEGORIES,
                "last_seen": entry.last_seen,
            }
            for entry in self._entries.values()
        ]
        rows.sort(key=lambda row: row["weight"], reverse=True)
        return {
            "autonomy_weight": self.autonomy_weight,
            "propose_floor": self.propose_floor,
            "categories": dict(sorted(CATEGORY_WEIGHTS.items(), key=lambda kv: -kv[1])),
            "rows": rows[:limit],
            "tracked": len(rows),
        }
