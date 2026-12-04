"""MCP server over HTTP (JSON-RPC 2.0), mounted at /mcp on the gateway.

Implements the MCP handshake and tool surface directly so Hermes can register the harness
as a workspace-scoped MCP server with no extra process. `initialize`, `tools/list` and
`tools/call` are real; tool failures are returned as `isError: true` content, never as a
successful empty result.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from harness.orchestration.bridge import TOOLS

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "harness", "version": "1.0.0"}


def build_mcp_router(dispatcher: Any) -> APIRouter:
    router = APIRouter()

    @router.post("/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        try:
            payload = await request.json()
        except (json.JSONDecodeError, ValueError):
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32700, "message": "parse error"}},
                status_code=400,
            )
        if isinstance(payload, list):  # batched requests
            results = [await _handle(dispatcher, item) for item in payload]
            results = [r for r in results if r is not None]
            return JSONResponse(results) if results else Response(status_code=202)
        result = await _handle(dispatcher, payload)
        return Response(status_code=202) if result is None else JSONResponse(result)

    @router.get("/mcp")
    async def mcp_stream() -> Response:
        # No server-initiated messages, so the spec permits refusing the SSE stream.
        return Response(status_code=405, headers={"Allow": "POST"})

    return router


async def _handle(dispatcher: Any, message: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(message.get("id") if isinstance(message, dict) else None,
                      -32600, "invalid request")
    method = message.get("method", "")
    request_id = message.get("id")
    params = message.get("params") or {}

    if method == "initialize":
        return _ok(request_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": (
                "Proactive AI Agent Harness. Use harness_integration_status before "
                "claiming an integration works; use harness_approvals to approve or reject "
                "proposed actions."
            ),
        })
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return _ok(request_id, {})
    if method == "tools/list":
        return _ok(request_id, {"tools": TOOLS})
    if method == "tools/call":
        name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        result = await dispatcher.call(name, arguments)
        text = json.dumps(result, default=str, indent=2)
        return _ok(request_id, {
            "content": [{"type": "text", "text": text}],
            "isError": not bool(result.get("ok")),
        })
    if method in ("resources/list", "prompts/list"):
        key = "resources" if method.startswith("resources") else "prompts"
        return _ok(request_id, {key: []})
    return _error(request_id, -32601, f"method not found: {method}")


def _ok(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
