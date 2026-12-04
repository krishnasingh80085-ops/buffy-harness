#!/usr/bin/env python
"""UI verification gate for the Proactive AI Agent Harness.

Checks, against the live stack, that:

  * the workspace Hermes dashboard answers on 9219,
  * the harness control plane serves its SPA and every tab's API on 9220,
  * the WebSocket feed delivers its history frame,
  * the gateway answers on 9221 and speaks MCP (initialize/list/call) and A2A,
  * the Textual approval client imports and mounts headless,
  * every integration reports one of the five legal health states.

Playwright/DOM: when Playwright is not installed the DOM assertions are made
against the served HTML/JS instead, and the browser check is reported as SKIP
(never silently passed).

Exit code 0 only when every executed check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HEALTH_STATES = {"active", "ready-needs-config", "sidecar-stopped", "degraded", "disabled"}


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def _add(self, status: str, name: str, detail: str = "") -> None:
        self.rows.append((status, name, detail))
        mark = {"PASS": "ok  ", "FAIL": "FAIL", "SKIP": "skip", "INFO": "info"}[status]
        print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""), flush=True)

    def ok(self, name: str, detail: str = "") -> None:
        self._add("PASS", name, detail)

    def fail(self, name: str, detail: str = "") -> None:
        self._add("FAIL", name, detail)

    def skip(self, name: str, detail: str = "") -> None:
        self._add("SKIP", name, detail)

    def info(self, name: str, detail: str = "") -> None:
        self._add("INFO", name, detail)

    @property
    def failures(self) -> list[tuple[str, str, str]]:
        return [row for row in self.rows if row[0] == "FAIL"]


def get(url: str, timeout: float = 20.0) -> tuple[int, str, str]:
    request = urllib.request.Request(url, headers={"Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace"), response.headers.get(
                "Content-Type", ""
            )
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), exc.headers.get("Content-Type", "")


def post_json(url: str, payload: dict[str, Any], timeout: float = 60.0) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, body


def check_hermes(report: Report, dashboard: str) -> None:
    try:
        status, body, content_type = get(dashboard + "/", timeout=15)
    except Exception as exc:  # noqa: BLE001
        report.fail("hermes dashboard :9219 reachable", f"{type(exc).__name__}: {exc}")
        return
    if status == 200 and "html" in content_type.lower() and len(body) > 200:
        report.ok("hermes dashboard :9219 reachable", f"{len(body)} bytes html")
    else:
        report.fail("hermes dashboard :9219 reachable", f"status={status} type={content_type}")


def check_spa(report: Report, ui: str) -> None:
    try:
        status, html, content_type = get(ui + "/", timeout=15)
    except Exception as exc:  # noqa: BLE001
        report.fail("SPA index served", f"{type(exc).__name__}: {exc}")
        return
    if status != 200 or "html" not in content_type.lower():
        report.fail("SPA index served", f"status={status} type={content_type}")
        return
    required = [
        'id="nav"',
        'id="view-proactive"',
        'id="view-approvals"',
        'id="view-integrations"',
        'id="view-governance"',
        'id="view-hermes"',
        'id="kill-chip"',
        'id="ws-chip"',
        'id="budget-chip"',
    ]
    missing = [needle for needle in required if needle not in html]
    if missing:
        report.fail("SPA index has every control surface", "missing " + ", ".join(missing))
    else:
        report.ok("SPA index has every control surface", f"{len(required)} anchors")

    status, js, _ = get(ui + "/static/app.js", timeout=15)
    if status == 200 and "new WebSocket" in js and "/ws" in js:
        report.ok("SPA bundle wires the live feed", f"{len(js)} bytes")
    else:
        report.fail("SPA bundle wires the live feed", f"status={status}")

    status, css, _ = get(ui + "/static/styles.css", timeout=15)
    report.ok("SPA stylesheet served", f"{len(css)} bytes") if status == 200 else report.fail(
        "SPA stylesheet served", f"status={status}"
    )


def check_api(report: Report, ui: str) -> None:
    expected_port = urllib.parse.urlparse(ui).port or 80
    checks: list[tuple[str, str, Any]] = [
        ("health", "/api/health", lambda d: d.get("ok") is True and d.get("ports", {}).get("ui") == expected_port),
        (
            "overview",
            "/api/overview",
            lambda d: d.get("ok") is True and d.get("integrations", {}).get("total") == 63,
        ),
        (
            "integrations",
            "/api/integrations",
            lambda d: d.get("ok") is True and len(d.get("rows") or []) == 63,
        ),
        ("approvals", "/api/approvals", lambda d: d.get("ok") is True and "counts" in d),
        (
            "governance",
            "/api/governance",
            lambda d: d.get("ok") is True
            and {"kill_switch", "budget", "roles", "trust", "audit"} <= set(d),
        ),
        ("audit", "/api/audit", lambda d: d.get("ok") is True and d.get("chain_ok") is True),
        ("memory", "/api/memory", lambda d: d.get("ok") is True and "stats" in d),
        ("proactive", "/api/proactive", lambda d: d.get("ok") is True and "events" in d),
        ("evals", "/api/evals/run", lambda d: d.get("ok") is True),
    ]
    for name, path, predicate in checks:
        try:
            status, body, _ = get(ui + path, timeout=45)
            data = json.loads(body)
        except Exception as exc:  # noqa: BLE001
            report.fail(f"api {name}", f"{type(exc).__name__}: {exc}")
            continue
        if status != 200:
            report.fail(f"api {name}", f"status={status}")
        elif not predicate(data):
            report.fail(f"api {name}", "payload contract mismatch")
        else:
            report.ok(f"api {name}", path)

    # integration health states must be legal, and every row must be implemented
    try:
        _, body, _ = get(ui + "/api/integrations", timeout=45)
        rows = json.loads(body).get("rows") or []
        illegal = sorted({row.get("status") for row in rows if row.get("status") not in HEALTH_STATES})
        unimplemented = [row.get("id") for row in rows if not row.get("implemented")]
        if illegal:
            report.fail("integration health vocabulary", "illegal states " + ", ".join(map(str, illegal)))
        elif unimplemented:
            report.fail("integration coverage", f"{len(unimplemented)} unimplemented adapters")
        else:
            counts: dict[str, int] = {}
            for row in rows:
                counts[str(row.get("status"))] = counts.get(str(row.get("status")), 0) + 1
            report.ok("integration health vocabulary", json.dumps(counts, sort_keys=True))
    except Exception as exc:  # noqa: BLE001
        report.fail("integration health vocabulary", f"{type(exc).__name__}: {exc}")

    # one-click self-test route must answer with a real adapter result
    try:
        status, payload = post_json(ui + "/api/integrations/mcp-python-sdk/self-test", {}, timeout=90)
        if status == 200 and payload and payload.get("ok") is True and "result" in payload:
            report.ok("self-test route", f"state={payload['result'].get('state')}")
        else:
            report.fail("self-test route", f"status={status} payload={str(payload)[:160]}")
    except Exception as exc:  # noqa: BLE001
        report.fail("self-test route", f"{type(exc).__name__}: {exc}")

    # router preview must return a decision even without provider keys
    try:
        status, body, _ = get(ui + "/api/router/preview?prompt=summarise+inbox", timeout=30)
        payload = json.loads(body)
        route = (payload or {}).get("route") or {}
        if status == 200 and route.get("model"):
            report.ok("router preview", f"model={route.get('model')}")
        else:
            report.fail("router preview", f"status={status} payload={str(payload)[:160]}")
    except Exception as exc:  # noqa: BLE001
        report.fail("router preview", f"{type(exc).__name__}: {exc}")


async def _ws_check(ui: str) -> tuple[bool, str]:
    import websockets

    url = ui.replace("http://", "ws://").replace("https://", "wss://") + "/ws"
    async with websockets.connect(url, open_timeout=10, close_timeout=5) as socket:
        raw = await asyncio.wait_for(socket.recv(), timeout=25)
        frame = json.loads(raw)
        if frame.get("type") == "history" and isinstance(frame.get("events"), list):
            return True, f"{len(frame['events'])} history events"
        return False, f"unexpected frame {str(frame)[:120]}"


def check_ws(report: Report, ui: str) -> None:
    try:
        ok, detail = asyncio.run(_ws_check(ui))
    except Exception as exc:  # noqa: BLE001
        report.fail("websocket feed", f"{type(exc).__name__}: {exc}")
        return
    report.ok("websocket feed", detail) if ok else report.fail("websocket feed", detail)


def check_gateway(report: Report, gateway: str) -> None:
    try:
        status, body, _ = get(gateway + "/health", timeout=15)
        data = json.loads(body)
        if status == 200 and data.get("ok") is True and data.get("mcp") == "/mcp":
            report.ok("gateway :9221 health", "mcp + a2a mounted")
        else:
            report.fail("gateway :9221 health", f"status={status} payload={str(data)[:120]}")
    except Exception as exc:  # noqa: BLE001
        report.fail("gateway :9221 health", f"{type(exc).__name__}: {exc}")

    try:
        status, payload = post_json(
            gateway + "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "verify_ui", "version": "1"},
                },
            },
            timeout=30,
        )
        info = (payload or {}).get("result", {}).get("serverInfo", {})
        if status == 200 and info.get("name") == "harness":
            report.ok("mcp initialize", f"protocol {payload['result'].get('protocolVersion')}")
        else:
            report.fail("mcp initialize", f"status={status} payload={str(payload)[:160]}")
    except Exception as exc:  # noqa: BLE001
        report.fail("mcp initialize", f"{type(exc).__name__}: {exc}")

    try:
        status, payload = post_json(
            gateway + "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, timeout=30
        )
        tools = (payload or {}).get("result", {}).get("tools") or []
        if status == 200 and len(tools) >= 8:
            report.ok("mcp tools/list", f"{len(tools)} tools")
        else:
            report.fail("mcp tools/list", f"status={status} tools={len(tools)}")
    except Exception as exc:  # noqa: BLE001
        report.fail("mcp tools/list", f"{type(exc).__name__}: {exc}")

    try:
        status, payload = post_json(
            gateway + "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "harness_integration_status", "arguments": {}},
            },
            timeout=120,
        )
        content = (payload or {}).get("result", {}).get("content") or []
        parsed = json.loads(content[0]["text"]) if content else {}
        rows = parsed.get("result") or []
        if status == 200 and len(rows) == 63:
            report.ok("mcp tools/call harness_integration_status", f"{len(rows)} integrations")
        else:
            report.fail("mcp tools/call harness_integration_status", f"status={status} rows={len(rows)}")
    except Exception as exc:  # noqa: BLE001
        report.fail("mcp tools/call harness_integration_status", f"{type(exc).__name__}: {exc}")

    try:
        status, body, _ = get(gateway + "/.well-known/agent-card.json", timeout=15)
        card = json.loads(body)
        if status == 200 and card.get("name"):
            report.ok("a2a agent card", str(card.get("name")))
        else:
            report.fail("a2a agent card", f"status={status}")
    except Exception as exc:  # noqa: BLE001
        report.fail("a2a agent card", f"{type(exc).__name__}: {exc}")


def check_webhook_feed(report: Report, ui: str, gateway: str) -> None:
    """A gateway webhook must reach the UI process, not just the gateway's own bus."""
    probe = uuid.uuid4().hex[:10]
    try:
        status, payload = post_json(
            gateway + "/webhook/verify", {"probe": probe, "note": "verify_ui"}, timeout=30
        )
    except Exception as exc:  # noqa: BLE001
        report.fail("webhook reaches the ui feed", f"{type(exc).__name__}: {exc}")
        return
    accepted = (payload or {}).get("accepted") if isinstance(payload, dict) else None
    if status != 200 or not accepted:
        report.fail("webhook reaches the ui feed", f"status={status} payload={str(payload)[:160]}")
        return
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            _, body, _ = get(ui + "/api/proactive", timeout=15)
            events = json.loads(body).get("events") or []
        except Exception:  # noqa: BLE001
            events = []
        for event in events:
            event_payload = event.get("payload") or {}
            if (
                event.get("kind") == "gateway.webhook"
                and event_payload.get("file") == accepted
                and event_payload.get("source") == "verify"
            ):
                report.ok("webhook reaches the ui feed", f"{accepted}")
                return
        time.sleep(1)
    report.fail(
        "webhook reaches the ui feed",
        f"{accepted} accepted by the gateway but never appeared in /api/proactive",
    )


def check_tui(report: Report, ui: str) -> None:
    try:
        from harness.ui.tui import ApprovalsApp

        async def run() -> None:
            app = ApprovalsApp(ui)
            async with app.run_test() as pilot:
                await pilot.pause()
                assert app.query_one("#list") is not None
                assert app.query_one("#diff-body") is not None

        asyncio.run(run())
        report.ok("textual approval client mounts", "list + diff pane present")
    except Exception as exc:  # noqa: BLE001
        report.fail("textual approval client mounts", f"{type(exc).__name__}: {exc}")


def check_playwright(report: Report, ui: str) -> None:
    if importlib.util.find_spec("playwright") is None:
        report.skip(
            "playwright DOM render",
            "playwright not installed in .venvs/core; DOM asserted against served HTML/JS",
        )
        return
    try:  # pragma: no cover - only runs where playwright is installed
        from playwright.sync_api import sync_playwright

        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            page = browser.new_page()
            errors: list[str] = []
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.goto(ui + "/", wait_until="networkidle", timeout=30000)
            page.wait_for_selector("#view-proactive.active", timeout=15000)
            cards = page.locator("#proactive-stats .stat").count()
            browser.close()
            if errors:
                report.fail("playwright DOM render", f"{len(errors)} console errors: {errors[:2]}")
            else:
                report.ok("playwright DOM render", f"{cards} stat cards rendered")
    except Exception as exc:  # noqa: BLE001
        report.fail("playwright DOM render", f"{type(exc).__name__}: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Proactive Harness UI verification gate")
    parser.add_argument("--ui", default="http://127.0.0.1:9220")
    parser.add_argument("--gateway", default="http://127.0.0.1:9221")
    parser.add_argument("--dashboard", default="http://127.0.0.1:9219")
    args = parser.parse_args()

    report = Report()
    print(f"verify_ui: {args.ui} · {args.gateway} · {args.dashboard}", flush=True)
    check_hermes(report, args.dashboard.rstrip("/"))
    check_spa(report, args.ui.rstrip("/"))
    check_api(report, args.ui.rstrip("/"))
    check_ws(report, args.ui.rstrip("/"))
    check_gateway(report, args.gateway.rstrip("/"))
    check_webhook_feed(report, args.ui.rstrip("/"), args.gateway.rstrip("/"))
    check_tui(report, args.ui.rstrip("/"))
    check_playwright(report, args.ui.rstrip("/"))

    passed = sum(1 for row in report.rows if row[0] == "PASS")
    skipped = sum(1 for row in report.rows if row[0] == "SKIP")
    failed = report.failures
    print(f"\n{passed} passed, {len(failed)} failed, {skipped} skipped", flush=True)
    if failed:
        for _, name, detail in failed:
            print(f"  FAILED: {name} — {detail}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
