"""Proactive webhook, A2A and MCP gateway (default 127.0.0.1:9221).

Three surfaces, all real:

* ``/mcp`` — JSON-RPC 2.0 MCP endpoint backed by the same ToolDispatcher the UI uses.
* ``/webhook/{source}`` — drops a JSON envelope into the proactive inbox; the next
  sense cycle turns it into a staged, approvable change set.
* ``/a2a`` + ``/.well-known/agent-card.json`` — minimal A2A agent surface that dispatches
  to harness tools and reports honest capability discovery.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from harness.core.config import HarnessConfig, get_config
from harness.core.event_relay import journal_writer, record_for
from harness.mcp_servers.http import build_mcp_router
from harness.orchestration.bridge import TOOLS
from harness.runtime import Harness


def create_gateway(harness: Harness | None = None) -> FastAPI:
    state: dict[str, Any] = {"harness": harness, "error": ""}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["harness"] is None:
            try:
                state["harness"] = Harness(get_config())
            except Exception as exc:  # noqa: BLE001
                state["error"] = f"{type(exc).__name__}: {exc}"
        if state["harness"] is not None:
            try:
                await state["harness"].start()
            except Exception as exc:  # noqa: BLE001
                state["error"] = f"{type(exc).__name__}: {exc}"
        yield
        if state["harness"] is not None:
            try:
                await asyncio.wait_for(state["harness"].stop(), timeout=10)
            except Exception:  # noqa: BLE001
                pass

    app = FastAPI(title="Proactive Harness Gateway", version="1.0.0", lifespan=lifespan)

    def h() -> Harness:
        current = state["harness"]
        if current is None:
            raise HTTPException(status_code=503, detail=state["error"] or "harness unavailable")
        return current

    @app.get("/health")
    async def health() -> dict[str, Any]:
        cfg = get_config()
        return {
            "ok": state["harness"] is not None and not state["error"],
            "error": state["error"],
            "mcp": "/mcp",
            "a2a": "/a2a",
            "webhook_template": "/webhook/{source}",
            "gateway_port": cfg.gateway_port,
            "ts": time.time(),
        }

    # -- MCP -----------------------------------------------------------
    class _LazyDispatcher:
        """Resolves the live harness per call so /mcp works even if startup was slow."""

        async def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
            current = state["harness"]
            if current is None:
                return {"ok": False, "error": state["error"] or "harness unavailable"}
            return await current.dispatcher.call(name, arguments)

    app.include_router(build_mcp_router(_LazyDispatcher()))  # type: ignore[arg-type]

    def _dispatcher():
        current = state["harness"]
        if current is None:
            raise HTTPException(status_code=503, detail=state["error"] or "harness unavailable")
        return current.dispatcher

    # -- webhooks ------------------------------------------------------
    def _check_token(request: Request) -> str:
        expected = os.environ.get("HARNESS_WEBHOOK_TOKEN", "").strip()
        if not expected:
            return "loopback-open"
        supplied = request.headers.get("x-harness-token", "")
        if not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=401, detail="invalid webhook token")
        return "token"

    @app.post("/webhook/{source}")
    async def webhook(source: str, request: Request) -> dict[str, Any]:
        _check_token(request)
        cfg: HarnessConfig = get_config()
        inbox = Path(cfg.state_dir) / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        raw = await request.body()
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw.decode("utf-8", "replace")}
        envelope = {
            "source": source,
            "received_at": time.time(),
            "headers": {k.lower(): v for k, v in request.headers.items()
                        if k.lower() not in ("authorization", "x-harness-token")},
            "payload": payload,
        }
        name = f"{source}-{int(time.time())}-{uuid.uuid4().hex[:6]}.json"
        path = inbox / name
        path.write_text(json.dumps(envelope, indent=2, default=str), encoding="utf-8")
        feed_event = {"source": source, "file": name, "bytes": len(raw)}
        if state["harness"] is not None:
            try:
                state["harness"].bus.publish("gateway.webhook", feed_event, source="gateway")
            except Exception:  # noqa: BLE001
                pass
        # The UI runs in its own process with its own bus; the shared journal is how this
        # event reaches its live feed.
        journal_writer(Path(cfg.state_dir)).append(
            record_for("gateway.webhook", feed_event)
        )
        return {"ok": True, "accepted": path.name, "note":
                "queued in the proactive inbox; next sense cycle stages an approval"}

    # -- A2A -----------------------------------------------------------
    def _agent_card() -> dict[str, Any]:
        cfg = get_config()
        return {
            "name": "proactive-harness",
            "description": "Proactive AI agent harness layered on Hermes Agent.",
            "url": cfg.gateway_url,
            "version": "1.0.0",
            "protocolVersion": "0.2.5",
            "capabilities": {"streaming": False, "pushNotifications": False},
            "defaultInputModes": ["text/plain", "application/json"],
            "defaultOutputModes": ["application/json"],
            "skills": [
                {
                    "id": tool["name"],
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "tags": ["harness", "hermes"],
                }
                for tool in TOOLS
            ],
        }

    @app.get("/.well-known/agent-card.json")
    async def agent_card() -> dict[str, Any]:
        return _agent_card()

    @app.post("/a2a")
    async def a2a(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse(status_code=400, content={
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "parse error"}})
        rpc_id = body.get("id")
        method = body.get("method", "")
        params = body.get("params") or {}
        if method not in ("message/send", "message/stream"):
            return JSONResponse(content={
                "jsonrpc": "2.0", "id": rpc_id,
                "error": {"code": -32601, "message": f"unsupported method {method}"}})
        metadata = params.get("metadata") or {}
        tool = str(metadata.get("tool", "harness_governance_snapshot"))
        arguments = metadata.get("arguments") or {}
        try:
            result = await asyncio.wait_for(
                _dispatcher().call(tool, arguments), timeout=60
            )
        except Exception as exc:  # noqa: BLE001 - A2A reports failure as data
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        text = json.dumps(result, default=str, indent=2)
        message = {
            "role": "agent",
            "parts": [{"kind": "text", "text": text}],
            "messageId": f"m-{uuid.uuid4().hex[:12]}",
        }
        return JSONResponse(content={
            "jsonrpc": "2.0", "id": rpc_id,
            "result": {"kind": "message", "message": message, "final": True},
        })

    return app


def build_app_for(harness_factory: Callable[[], Harness] | None = None) -> FastAPI:
    harness = harness_factory() if harness_factory else None
    return create_gateway(harness)


def main() -> int:
    parser = argparse.ArgumentParser(description="Proactive Harness Gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9221)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("refusing to bind a non-loopback address")
    uvicorn.run(create_gateway(), host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
