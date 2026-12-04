"""Sensors that produce real observations from local state.

Each sensor reads an actual source (state file, supervisor snapshot, budget meter, inbox
directory, calendar file, disk usage) and returns nothing when there is nothing to see.
No sensor fabricates an event to make the feed look alive.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from harness.proactive.weights import classify_text


@dataclass(slots=True)
class Observation:
    key: str
    title: str
    detail: str
    severity: str = "info"  # info | notice | warn | critical
    action_class: str = "notify"
    source: str = "sensor"
    category: str = ""  # bills | security | work | ... (see weights.py)
    weight: float = 0.0  # filled in by the PriorityModel during prioritize
    payload: dict[str, Any] = field(default_factory=dict)
    edits: dict[str, str] | None = None


class Sensor(Protocol):
    name: str

    async def sense(self) -> list[Observation]:  # pragma: no cover - protocol
        ...


class TimerSensor:
    """Due timers from `.harness_state/timers.json` (the harness's own cron table)."""

    name = "timers"

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        return raw if isinstance(raw, list) else list(raw.get("timers", []))

    def _write(self, timers: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"timers": timers}, indent=2), encoding="utf-8")

    async def sense(self) -> list[Observation]:
        now = time.time()
        timers = self._read()
        observations: list[Observation] = []
        for timer in timers:
            every = float(timer.get("every_seconds", 0) or 0)
            last = float(timer.get("last_fired", 0) or 0)
            if every <= 0 or now - last < every:
                continue
            timer["last_fired"] = now
            observations.append(
                Observation(
                    key=f"timer:{timer.get('id', timer.get('name', 'anon'))}",
                    title=f"Timer due: {timer.get('name', timer.get('id', 'timer'))}",
                    detail=timer.get("detail", "scheduled check reached its interval"),
                    severity=str(timer.get("severity", "notice")),
                    action_class=str(timer.get("action_class", "notify")),
                    source="timers",
                    category=str(timer.get("category", "unknown")),
                    payload={"timer": timer.get("id"), "every_seconds": every},
                )
            )
        if observations:
            self._write(timers)
        return observations


class IntegrationSensor:
    """Adapters that are degraded or that changed state since the last cycle."""

    name = "integrations"

    def __init__(self, supervisor: Any, state_path: Path) -> None:
        self.supervisor = supervisor
        self.state_path = Path(state_path)

    def _previous(self) -> dict[str, str]:
        if not self.state_path.is_file():
            return {}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    async def sense(self) -> list[Observation]:
        rows = self.supervisor.snapshot()
        current = {row["id"]: row["status"] for row in rows}
        previous = self._previous()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(current, indent=2), encoding="utf-8")
        observations: list[Observation] = []
        for row in rows:
            before = previous.get(row["id"])
            label = row.get("name") or row["id"]
            if row["status"] == "degraded":
                observations.append(
                    Observation(
                        key=f"integration-degraded:{row['id']}",
                        title=f"Integration degraded: {label}",
                        detail=row.get("detail") or "adapter reported degraded health",
                        severity="warn",
                        action_class="diagnose-integration",
                        source="integrations",
                        category="integration",
                        payload={"id": row["id"], "tier": row.get("tier")},
                    )
                )
            elif before and before != row["status"] and row["status"] == "active":
                observations.append(
                    Observation(
                        key=f"integration-recovered:{row['id']}:{row['status']}",
                        title=f"Integration recovered: {label}",
                        detail=f"{before} -> {row['status']}",
                        severity="info",
                        action_class="notify",
                        source="integrations",
                        category="integration",
                        payload={"id": row["id"]},
                    )
                )
        return observations


class BudgetSensor:
    name = "budget"

    def __init__(self, budget: Any) -> None:
        self.budget = budget

    async def sense(self) -> list[Observation]:
        state = self.budget.state()
        limit = float(getattr(state, "ceiling_usd", 0) or 0)
        spent = float(getattr(state, "spent_usd", 0) or 0)
        if limit <= 0:
            return []
        ratio = spent / limit
        if ratio < 0.8:
            return []
        severity = "critical" if ratio >= 1.0 else "warn"
        return [
            Observation(
                key=f"budget:{severity}:{int(ratio * 10)}",
                title=f"Daily budget at {ratio:.0%}",
                detail=f"spent ${spent:.2f} of ${limit:.2f} today",
                severity=severity,
                action_class="budget-review",
                source="budget",
                category="bills",
                payload={"spent_usd": spent, "limit_usd": limit, "ratio": round(ratio, 3)},
            )
        ]


class InboxSensor:
    """Files dropped into the harness inbox produce a staged triage note (a real diff)."""

    name = "inbox"

    def __init__(self, inbox: Path, outbox: Path) -> None:
        self.inbox = Path(inbox)
        self.outbox = Path(outbox)

    async def sense(self) -> list[Observation]:
        if not self.inbox.is_dir():
            return []
        observations: list[Observation] = []
        for path in sorted(self.inbox.iterdir()):
            if not path.is_file() or path.name.startswith("."):
                continue
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()[:12]
            sample = f"{path.name} {raw[:4096].decode('utf-8', 'replace')}"
            note_rel = f".harness_state/outbox/{path.stem}.triage.md"
            note = (
                f"# Triage: {path.name}\n\n"
                f"- source: `{path}`\n"
                f"- bytes: {path.stat().st_size}\n"
                f"- sha256: `{digest}`\n"
                f"- detected: {time.strftime('%Y-%m-%dT%H:%M:%S')}\n\n"
                "## Proposed handling\n\n"
                "1. Classify the document and extract action items.\n"
                "2. Attach extracted items to the proactive queue.\n"
                "3. Archive the original to the memory store.\n"
            )
            observations.append(
                Observation(
                    key=f"inbox:{path.name}:{digest}",
                    title=f"New inbox item: {path.name}",
                    detail=f"{path.stat().st_size} bytes, sha256 {digest}",
                    severity="notice",
                    action_class="triage-document",
                    source="inbox",
                    category=classify_text(sample),
                    payload={"file": str(path), "sha256": digest},
                    edits={note_rel: note},
                )
            )
        return observations


class CalendarSensor:
    """Events starting within the lookahead window from any .ics in the state dir."""

    name = "calendar"

    def __init__(self, state_dir: Path, lookahead_minutes: int = 90) -> None:
        self.state_dir = Path(state_dir)
        self.lookahead = lookahead_minutes

    async def sense(self) -> list[Observation]:
        try:
            from icalendar import Calendar
        except ImportError:
            return []
        if not self.state_dir.is_dir():
            return []
        observations: list[Observation] = []
        now = time.time()
        for ics in self.state_dir.glob("*.ics"):
            try:
                calendar = Calendar.from_ical(ics.read_bytes())
            except Exception:  # noqa: BLE001 - malformed calendar is skipped, not fatal
                continue
            for component in calendar.walk("VEVENT"):
                start = component.get("DTSTART")
                if start is None:
                    continue
                try:
                    start_ts = start.dt.timestamp()
                except AttributeError:
                    continue
                delta = start_ts - now
                if 0 <= delta <= self.lookahead * 60:
                    summary = str(component.get("SUMMARY", "untitled event"))
                    observations.append(
                        Observation(
                            key=f"calendar:{ics.name}:{summary}:{int(start_ts)}",
                            title=f"Upcoming: {summary}",
                            detail=f"starts in {int(delta // 60)} minutes",
                            severity="notice",
                            action_class="prepare-meeting",
                            source="calendar",
                            category="calendar",
                            payload={"starts_in_minutes": int(delta // 60)},
                        )
                    )
        return observations


class DiskSpaceSensor:
    name = "disk"

    def __init__(self, path: Path, threshold: float = 0.9) -> None:
        self.path = Path(path)
        self.threshold = threshold

    async def sense(self) -> list[Observation]:
        try:
            usage = shutil.disk_usage(str(self.path))
        except OSError:
            return []
        ratio = usage.used / usage.total if usage.total else 0.0
        if ratio < self.threshold:
            return []
        return [
            Observation(
                key=f"disk:{int(ratio * 100)}",
                title=f"Disk usage at {ratio:.0%}",
                detail=f"{usage.used / 1e9:.1f} GB used of {usage.total / 1e9:.1f} GB",
                severity="warn",
                action_class="cleanup-workspace",
                source="disk",
                category="maintenance",
                payload={"ratio": round(ratio, 3)},
            )
        ]


class WorkspaceSensor:
    """Git repositories with recent activity under the watched paths.

    This is how a project you keep returning to becomes a repeated, high-weight
    item: the sensor reports commits in the lookback window or an uncommitted
    tree, and every non-suppressed cycle counts as a touch on that repo's key.
    """

    name = "workspace"

    SKIP_DIRS = {
        ".git", ".venvs", ".harness_state", ".hermes_home", ".services",
        "node_modules", "hermes-agent", "__pycache__",
    }

    def __init__(
        self,
        roots: list[Path],
        lookback_hours: float = 24.0,
        max_repos: int = 20,
    ) -> None:
        self.roots = [Path(root) for root in roots]
        self.lookback_hours = float(lookback_hours)
        self.max_repos = int(max_repos)

    def _git(self, repo: Path, *args: str) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True, text=True, timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout if result.returncode == 0 else ""

    def _candidates(self) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()
        for root in self.roots:
            if not root.is_dir():
                continue
            possibilities = [root]
            try:
                possibilities.extend(
                    child for child in sorted(root.iterdir())
                    if child.is_dir() and child.name not in self.SKIP_DIRS
                    and not child.name.startswith(".")
                )
            except OSError:
                continue
            for candidate in possibilities:
                if (candidate / ".git").exists():
                    resolved = str(candidate.resolve())
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append(candidate)
            if len(found) >= self.max_repos:
                break
        return found[: self.max_repos]

    def _scan(self) -> list[Observation]:
        since = f"{self.lookback_hours:g} hours ago"
        observations: list[Observation] = []
        for repo in self._candidates():
            commits = self._git(repo, "rev-list", "--count", f"--since={since}", "HEAD").strip()
            try:
                commit_count = int(commits or 0)
            except ValueError:
                commit_count = 0
            dirty = bool(self._git(repo, "status", "--porcelain", "-uno").strip())
            if commit_count <= 0 and not dirty:
                continue
            state = "uncommitted changes" if dirty else "clean tree"
            observations.append(
                Observation(
                    key=f"repo:{repo.name}",
                    title=f"Active repo: {repo.name}",
                    detail=f"{commit_count} commits in {self.lookback_hours:g}h, {state}",
                    severity="notice",
                    action_class="review-workspace",
                    source="workspace",
                    category="work",
                    payload={
                        "path": str(repo),
                        "commits": commit_count,
                        "dirty": dirty,
                    },
                )
            )
        return observations

    async def sense(self) -> list[Observation]:
        return await asyncio.to_thread(self._scan)
