"""Calendar, mail, notification, task, dev-tool and app-platform integrations."""

from __future__ import annotations

import asyncio
import base64
import subprocess
from typing import Any

from harness.core.adapters import AdapterResult, HealthState, IntegrationAdapter
from harness.integrations import _util as u


class CaldavAdapter(IntegrationAdapter):
    """Tier 3: CalDAV calendars (requires the `caldav` client library)."""

    requires = ("CALDAV_URL", "CALDAV_USERNAME", "CALDAV_PASSWORD")

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["CALDAV_URL", "CALDAV_USERNAME", "CALDAV_PASSWORD"])
        if missing:
            return missing
        if not u.module_available("caldav"):
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG,
                                 "pip install caldav in .venvs/core")
        return await asyncio.to_thread(self._connect)

    def _connect(self) -> AdapterResult:
        import caldav

        client = caldav.DAVClient(
            url=u.env("CALDAV_URL"),
            username=u.env("CALDAV_USERNAME"),
            password=u.env("CALDAV_PASSWORD"),
        )
        principal = client.principal()
        calendars = principal.calendars()
        return AdapterResult(True, HealthState.ACTIVE,
                             f"{len(calendars)} calendar(s)",
                             data={"calendars": [str(c.name) for c in calendars][:20]})

    async def action_events(self, days: int = 7, **_: Any) -> AdapterResult:
        def fetch() -> AdapterResult:
            from datetime import datetime, timedelta

            import caldav

            client = caldav.DAVClient(
                url=u.env("CALDAV_URL"),
                username=u.env("CALDAV_USERNAME"),
                password=u.env("CALDAV_PASSWORD"),
            )
            start = datetime.now()
            end = start + timedelta(days=int(days))
            events = []
            for calendar in client.principal().calendars():
                for event in calendar.date_search(start=start, end=end, expand=True):
                    events.append(event.data[:400])
            return AdapterResult(True, HealthState.ACTIVE, f"{len(events)} event(s)",
                                 data={"events": events})

        return await asyncio.to_thread(fetch)


class IcalendarAdapter(IntegrationAdapter):
    """Tier 1: iCalendar (RFC 5545) parsing and generation."""

    async def probe(self) -> AdapterResult:
        return u.in_process("icalendar", package="icalendar")

    async def self_test(self) -> AdapterResult:
        try:
            from datetime import datetime

            import icalendar

            calendar = icalendar.Calendar()
            calendar.add("prodid", "-//harness//selftest//EN")
            event = icalendar.Event()
            event.add("summary", "Harness checkpoint")
            event.add("dtstart", datetime(2026, 12, 2, 9, 0))
            event.add("dtend", datetime(2026, 12, 2, 9, 30))
            calendar.add_component(event)
            raw = calendar.to_ical()
            parsed = icalendar.Calendar.from_ical(raw)
            summaries = [str(c.get("summary")) for c in parsed.walk() if c.name == "VEVENT"]
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        ok = summaries == ["Harness checkpoint"]
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             f"round-tripped {len(raw)} bytes", data={"summaries": summaries})


class HimalayaAdapter(IntegrationAdapter):
    """Tier 3: Himalaya CLI for local mail triage."""

    async def probe(self) -> AdapterResult:
        path = u.binary("himalaya")
        if not path:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG,
                                 "himalaya CLI not on PATH")
        try:
            completed = subprocess.run([path, "--version"], capture_output=True, text=True,
                                       timeout=10)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return AdapterResult(False, HealthState.DEGRADED, str(exc))
        if completed.returncode != 0:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG,
                                 (completed.stderr or "").strip()[:200] or "himalaya failed")
        return AdapterResult(True, HealthState.ACTIVE, "himalaya CLI ready")


class AppriseAdapter(IntegrationAdapter):
    """Tier 1: Apprise notification fan-out (Slack, mail, Telegram, ...)."""

    async def probe(self) -> AdapterResult:
        return u.in_process("apprise", package="apprise")

    async def self_test(self) -> AdapterResult:
        try:
            import apprise

            registry = apprise.Apprise()
            added = registry.add("json://127.0.0.1/harness-selftest")
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        return AdapterResult(bool(added), HealthState.ACTIVE if added else HealthState.DEGRADED,
                             "Apprise accepted a json:// URL" if added else "URL rejected")

    async def action_notify(self, title: str = "Harness", body: str = "",
                            url: str = "", **_: Any) -> AdapterResult:
        import apprise

        target = url or u.env("APPRISE_URLS")
        if not target:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG,
                                 "pass url or set APPRISE_URLS")
        registry = apprise.Apprise()
        if not registry.add(target):
            return AdapterResult(False, HealthState.DEGRADED, "no valid notification URLs")
        sent = await asyncio.to_thread(registry.notify, body or title, title)
        return AdapterResult(bool(sent), HealthState.ACTIVE if sent else HealthState.DEGRADED,
                             "notification sent" if sent else "notification failed")


class TaskwarriorAdapter(IntegrationAdapter):
    """Tier 3: Taskwarrior CLI as the task-of-record queue."""

    async def probe(self) -> AdapterResult:
        path = u.binary("task")
        if not path:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG,
                                 "task CLI not on PATH (install Taskwarrior)")
        try:
            completed = subprocess.run([path, "--version"], capture_output=True, text=True,
                                       timeout=10)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return AdapterResult(False, HealthState.DEGRADED, str(exc))
        if completed.returncode != 0:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG,
                                 (completed.stderr or "").strip()[:200])
        return AdapterResult(True, HealthState.ACTIVE,
                             f"task {completed.stdout.strip()}")


class HomeAssistantAdapter(IntegrationAdapter):
    """Tier 3: Home Assistant REST API for home triggers/actions."""

    requires = ("HA_URL", "HA_TOKEN")

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["HA_URL", "HA_TOKEN"])
        if missing:
            return missing
        base = u.env("HA_URL").rstrip("/")
        result = await u.http_probe(f"{base}/api/", headers={
            "Authorization": f"Bearer {u.env('HA_TOKEN')}"}, expect_json=True)
        if result.ok:
            result.detail = "Home Assistant API running"
        return result


class ERPNextAdapter(IntegrationAdapter):
    """Tier 3: ERPNext/Frappe REST for invoices and receivables."""

    requires = ("ERPNEXT_URL", "ERPNEXT_API_KEY", "ERPNEXT_API_SECRET")

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["ERPNEXT_URL", "ERPNEXT_API_KEY", "ERPNEXT_API_SECRET"])
        if missing:
            return missing
        base = u.env("ERPNEXT_URL").rstrip("/")
        token = f"{u.env('ERPNEXT_API_KEY')}:{u.env('ERPNEXT_API_SECRET')}"
        headers = {"Authorization": f"token {token}"}
        result = await u.http_probe(
            f"{base}/api/method/frappe.auth.get_logged_user", headers=headers, expect_json=True
        )
        if result.ok:
            result.detail = "ERPNext session authenticated"
        return result


class SentryAdapter(IntegrationAdapter):
    """Tier 1 SDK + Tier 3 DSN: error reporting for harness workers."""

    requires = ("SENTRY_DSN",)

    async def probe(self) -> AdapterResult:
        base = u.in_process("sentry_sdk", package="sentry-sdk")
        missing = u.require_env(["SENTRY_DSN"])
        if missing:
            base.state = HealthState.READY_NEEDS_CONFIG
            base.detail = "sentry-sdk installed; set SENTRY_DSN to enable reporting"
            return base
        return base

    async def self_test(self) -> AdapterResult:
        try:
            import sentry_sdk
            from sentry_sdk.transport import Transport

            captured: list[dict[str, Any]] = []

            class MemoryTransport(Transport):
                def capture_envelope(self, envelope):  # noqa: D401
                    captured.append({"items": len(envelope.items)})

            sentry_sdk.init(dsn=u.env("SENTRY_DSN"), transport=MemoryTransport(),
                            default_integrations=False)
            sentry_sdk.capture_message("harness selftest")
            sentry_sdk.flush(timeout=2)
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        return AdapterResult(bool(captured), HealthState.ACTIVE if captured else HealthState.DEGRADED,
                             f"{len(captured)} envelope(s) captured locally")


class TwentyAdapter(IntegrationAdapter):
    """Tier 3: Twenty CRM GraphQL API."""

    requires = ("TWENTY_URL", "TWENTY_API_KEY")

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["TWENTY_URL", "TWENTY_API_KEY"])
        if missing:
            return missing
        base = u.env("TWENTY_URL").rstrip("/")
        result = await u.http_probe(
            f"{base}/graphql",
            headers={"Authorization": f"Bearer {u.env('TWENTY_API_KEY')}",
                     "Content-Type": "application/json"},
            method="POST",
            json_body={"query": "query HarnessProbe { __typename }"},
            expect_json=True,
        )
        if result.ok and isinstance(result.data, dict) and result.data.get("errors"):
            return AdapterResult(False, HealthState.DEGRADED, str(result.data["errors"])[:300])
        return result


class ZammadAdapter(IntegrationAdapter):
    """Tier 3: Zammad helpdesk API for customer escalations."""

    requires = ("ZAMMAD_URL", "ZAMMAD_TOKEN")

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["ZAMMAD_URL", "ZAMMAD_TOKEN"])
        if missing:
            return missing
        base = u.env("ZAMMAD_URL").rstrip("/")
        result = await u.http_probe(
            f"{base}/api/v1/users/me",
            headers={"Authorization": f"Token token={u.env('ZAMMAD_TOKEN')}"},
            expect_json=True,
        )
        if result.ok and isinstance(result.data, dict):
            result.detail = f"authenticated as {result.data.get('login', 'unknown')}"
        return result


class TextualAdapter(IntegrationAdapter):
    """Tier 1: Textual TUI approval client."""

    async def probe(self) -> AdapterResult:
        return u.in_process("textual", package="textual")

    async def self_test(self) -> AdapterResult:
        try:
            from textual.app import App, ComposeResult
            from textual.widgets import Static

            class Probe(App):
                def compose(self) -> ComposeResult:
                    yield Static("harness")

            app = Probe()
            ok = hasattr(app, "run_test") and hasattr(app, "run_async")
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             "Textual App composed")


class DeltaAdapter(IntegrationAdapter):
    """Tier 3: delta CLI for human-readable approval diffs."""

    async def probe(self) -> AdapterResult:
        path = u.binary("delta")
        if not path:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG,
                                 "delta CLI not on PATH")
        return AdapterResult(True, HealthState.ACTIVE, f"delta at {path}")

    async def action_render(self, diff: str = "", **_: Any) -> AdapterResult:
        path = u.binary("delta")
        if not path:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG, "delta CLI not on PATH")
        if not diff:
            return AdapterResult(False, HealthState.DEGRADED, "diff is required")
        completed = subprocess.run([path, "--color-only"], input=diff, capture_output=True,
                                   text=True, timeout=20)
        if completed.returncode != 0:
            return AdapterResult(False, HealthState.DEGRADED,
                                 completed.stderr.strip()[:300])
        return AdapterResult(True, HealthState.ACTIVE, "diff rendered",
                             data={"rendered": completed.stdout[:4000]})


class GitPythonAdapter(IntegrationAdapter):
    """Tier 1: GitPython for approval diffs, commits and rollback."""

    async def probe(self) -> AdapterResult:
        return u.in_process("git", package="GitPython")

    async def self_test(self) -> AdapterResult:
        def exercise() -> AdapterResult:
            import shutil
            import tempfile

            import git

            sandbox = tempfile.mkdtemp(prefix="harness-git-", dir=str(self.config.state_dir))
            try:
                repo = git.Repo.init(sandbox)
                with repo.config_writer() as config:
                    config.set_value("user", "name", "Harness")
                    config.set_value("user", "email", "harness@localhost")
                target = self.config.state_dir / sandbox / "proposal.txt"
                target.write_text("version one\n", encoding="utf-8")
                repo.index.add(["proposal.txt"])
                repo.index.commit("baseline")
                target.write_text("version two\n", encoding="utf-8")
                diff = repo.git.diff("HEAD", "--", "proposal.txt")
                repo.git.checkout("--", "proposal.txt")
                restored = target.read_text(encoding="utf-8")
            finally:
                shutil.rmtree(sandbox, ignore_errors=True)
            ok = "version two" in diff and restored == "version one\n"
            return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                                 "diff generated and rollback restored the file",
                                 data={"diff": diff[:2000]})

        return await asyncio.to_thread(exercise)


class Pygit2Adapter(IntegrationAdapter):
    """Tier 3: libgit2 bindings for read-only repository inspection."""

    async def probe(self) -> AdapterResult:
        return u.in_process("pygit2", package="pygit2")


class BrowserUseAdapter(IntegrationAdapter):
    """Tier 2: browser-use autonomous browser worker."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "browser_use")


class PlaywrightAdapter(IntegrationAdapter):
    """Tier 2: Playwright browser automation in an isolated venv."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "playwright")


class FastAPIAdapter(IntegrationAdapter):
    """Tier 1: FastAPI is the substrate of the harness control plane."""

    async def probe(self) -> AdapterResult:
        return u.in_process("fastapi", package="fastapi")

    async def self_test(self) -> AdapterResult:
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient

            app = FastAPI()

            @app.get("/health")
            def health() -> dict[str, str]:
                return {"status": "ok"}

            response = TestClient(app).get("/health")
            ok = response.status_code == 200 and response.json() == {"status": "ok"}
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             "FastAPI route served in-process")
