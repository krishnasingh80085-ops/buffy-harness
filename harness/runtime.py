"""Composition root: one object that owns every harness subsystem.

The UI, the gateway and the TUI all talk to a `Harness` instance. Construction is
side-effect-light and every subsystem is independent, so a failure in one (memory, an
adapter, the proactive loop) degrades that panel instead of preventing the UI from serving.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from harness.core.config import HarnessConfig, get_config
from harness.core.events import EventBus, bus as default_bus
from harness.core.supervisor import AdapterSupervisor
from harness.evals.runner import builtin_suite
from harness.governance import Governance
from harness.memory import UnifiedMemory
from harness.orchestration.bridge import ToolDispatcher, mcp_manifest
from harness.orchestration.queue import TaskQueue
from harness.orchestration.router import ModelRouter
from harness.proactive.approvals import ApprovalQueue, Proposal
from harness.proactive.engine import ProactiveEngine
from harness.proactive.service import ProactiveService
from harness.proactive.weights import PriorityModel


class Harness:
    def __init__(self, config: HarnessConfig | None = None) -> None:
        self.config = config or get_config()
        self.bus: EventBus = default_bus
        self.started_at = time.time()
        self.state_error = ""

        self.governance = Governance(self.config)
        self.supervisor = AdapterSupervisor(self.config, event_bus=self.bus)
        self.memory = UnifiedMemory(self.config.state_dir / "memory.db")
        self.approvals = ApprovalQueue(
            self.config.approvals_file,
            diffs=self.governance.diffs,
            audit=self.governance.audit,
        )
        self.router = ModelRouter(self.governance.budget)
        self.queue = TaskQueue(event_bus=self.bus)
        self.priority = PriorityModel(
            self.config.state_dir / "weights.json",
            autonomy_weight=float(getattr(self.config, "autonomy_weight", 6.0)),
        )
        self.proactive = ProactiveEngine(
            self.config,
            self.supervisor,
            self.governance,
            self.approvals,
            self.memory,
            self.bus,
            priority=self.priority,
        )
        self.service = ProactiveService(
            self.proactive,
            interval_seconds=max(10.0, float(self.config.proactive_tick_s)),
            event_bus=self.bus,
            dry_run=False,
        )
        self.dispatcher = ToolDispatcher(self)
        self.evals = builtin_suite(self)
        self._register_action_handlers()
        self._sweep_task: asyncio.Task[None] | None = None

    # -- action handlers ------------------------------------------------
    def _register_action_handlers(self) -> None:
        self.approvals.register_handler("notify", self._act_notify)
        self.approvals.register_handler("diagnose-integration", self._act_diagnose)
        self.approvals.register_handler("budget-review", self._act_budget_review)
        self.approvals.register_handler("triage-document", self._act_outbox_note)
        self.approvals.register_handler("prepare-meeting", self._act_outbox_note)
        self.approvals.register_handler("cleanup-workspace", self._act_cleanup_report)
        self.approvals.register_handler("review-workspace", self._act_review_workspace)

    def _write_outbox(self, name: str, payload: dict[str, Any]) -> Path:
        outbox = self.config.state_dir / "outbox"
        outbox.mkdir(parents=True, exist_ok=True)
        path = outbox / "actions.jsonl"
        record = {"ts": time.time(), "kind": name, **payload}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
        return path

    async def _act_notify(self, proposal: Proposal) -> str:
        path = self._write_outbox(
            "notify",
            {"proposal": proposal.id, "title": proposal.title, "detail": proposal.rationale},
        )
        return f"queued notification in {path.name}"

    async def _act_outbox_note(self, proposal: Proposal) -> str:
        path = self._write_outbox(
            proposal.action_class,
            {"proposal": proposal.id, "title": proposal.title,
             "payload": proposal.payload},
        )
        return f"recorded {proposal.action_class} in {path.name}"

    async def _act_budget_review(self, proposal: Proposal) -> str:
        state = self.governance.budget.state()
        self.governance.audit.append(
            "harness", "budget.review",
            {"spent_usd": state.spent_usd, "ceiling_usd": state.ceiling_usd},
        )
        return (
            f"${state.spent_usd:.4f} spent of ${state.ceiling_usd:.2f} "
            f"({state.pct_used:.0f}%)"
        )

    async def _act_diagnose(self, proposal: Proposal) -> str:
        integration_id = str(proposal.payload.get("id", ""))
        if not integration_id:
            return "no integration id in proposal payload"
        result = await self.supervisor.self_test(integration_id)
        return f"{integration_id}: {result.get('state')} - {result.get('detail', '')}"

    async def _act_cleanup_report(self, proposal: Proposal) -> str:
        path = self._write_outbox(
            "cleanup-report",
            {"proposal": proposal.id, "payload": proposal.payload},
        )
        return f"wrote cleanup report to {path.name} (nothing deleted)"

    REVIEW_SKIP = {
        ".git", ".venvs", ".harness_state", ".hermes_home", ".services",
        "node_modules", "hermes-agent", "__pycache__", ".next", "dist", "build",
        ".pytest_cache", ".deepeval",
    }
    REVIEW_SUFFIXES = {
        ".py", ".md", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs",
        ".yaml", ".yml", ".toml",
    }

    async def _act_review_workspace(self, proposal: Proposal) -> str:
        """Review a watched repo and write the findings out; never edit its files."""
        path = Path(str(proposal.payload.get("path") or ""))
        if not path.is_dir():
            return f"workspace path missing: {path}"
        report = await asyncio.to_thread(self._workspace_review, path)
        outbox = self.config.state_dir / "outbox" / "reviews"
        outbox.mkdir(parents=True, exist_ok=True)
        target = outbox / f"{path.name}-{int(time.time())}.md"
        target.write_text(report, encoding="utf-8")
        self.bus.publish(
            "proactive.review",
            {"repo": path.name, "path": str(path), "report": str(target)},
            source="proactive",
        )
        return f"wrote review to {target.relative_to(self.config.state_dir)}"

    def _workspace_review(self, path: Path) -> str:
        def git(*args: str) -> str:
            try:
                result = subprocess.run(
                    ["git", "-C", str(path), *args],
                    capture_output=True, text=True, timeout=20,
                )
            except (OSError, subprocess.SubprocessError):
                return ""
            return result.stdout.strip() if result.returncode == 0 else ""

        status = git("status", "--short") or "(clean tree)"
        log = git("log", "-5", "--format=%h %ad %s", "--date=short") or "(no commits)"
        findings: list[str] = []
        scanned = 0
        for file in path.rglob("*"):
            if scanned >= 800 or len(findings) >= 25:
                break
            if any(part in self.REVIEW_SKIP for part in file.parts):
                continue
            if not file.is_file() or file.suffix not in self.REVIEW_SUFFIXES:
                continue
            scanned += 1
            try:
                lines = file.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                if "TODO" in line or "FIXME" in line:
                    try:
                        where = file.relative_to(path)
                    except ValueError:
                        where = file
                    findings.append(f"- `{where}:{number}` {line.strip()[:160]}")
                    if len(findings) >= 25:
                        break
        markers = "\n".join(findings) if findings else "(no TODO/FIXME markers)"
        return (
            f"# Workspace review: {path.name}\n\n"
            f"- generated: {time.strftime('%Y-%m-%dT%H:%M:%S')}\n"
            f"- scanned files: {scanned}\n\n"
            f"## Uncommitted changes\n\n```\n{status}\n```\n\n"
            f"## Recent commits\n\n```\n{log}\n```\n\n"
            f"## TODO / FIXME\n\n{markers}\n"
        )

    # -- lifecycle ------------------------------------------------------
    async def start(self) -> None:
        self.bus.bind_loop(asyncio.get_running_loop())
        self.queue.start()
        self.service.start()
        self._sweep_task = asyncio.create_task(self._initial_sweep())

    async def _initial_sweep(self) -> None:
        try:
            await self.supervisor.sweep()
        except Exception as exc:  # noqa: BLE001 - surfaced in /api/health, never fatal
            self.state_error = f"initial sweep failed: {type(exc).__name__}: {exc}"

    async def stop(self) -> None:
        await self.service.stop()
        await self.queue.stop()
        if self._sweep_task:
            self._sweep_task.cancel()
            try:
                await self._sweep_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._sweep_task = None

    # -- views ----------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        try:
            summary = self.supervisor.summary()
        except Exception as exc:  # noqa: BLE001
            summary = {"total": 0, "states": {}, "error": f"{type(exc).__name__}: {exc}"}
        return {
            "workspace": str(self.config.workspace),
            "hermes_home": str(self.config.hermes_home),
            "ports": {
                "hermes": self.config.hermes_port,
                "ui": self.config.ui_port,
                "gateway": self.config.gateway_port,
            },
            "hermes_url": self.config.hermes_url,
            "uptime_s": round(time.time() - self.started_at, 1),
            "integrations": summary,
            "proactive": self.service.snapshot(),
            "approvals": self.approvals.counts(),
            "governance": self.governance.snapshot(),
            "queue": self.queue.snapshot(),
            "memory": self.memory.stats(),
            "state_error": self.state_error,
        }

    def mcp_manifest(self) -> dict[str, Any]:
        return mcp_manifest(self.config.gateway_url)
