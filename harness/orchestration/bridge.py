"""A2A / MCP bridge: the harness's outward-facing agent surface.

Exposes the harness's own capabilities as MCP tool descriptors and speaks A2A JSON-RPC
to a remote agent when `A2A_ENDPOINT` is configured. Both paths are honest: an MCP
descriptor is a schema, not a claim that a call succeeded, and an A2A send returns the
remote error verbatim.
"""

from __future__ import annotations

from typing import Any

from harness.core.adapters import AdapterResult, HealthState

TOOLS: list[dict[str, Any]] = [
    {
        "name": "harness_proactive_tick",
        "description": "Run one proactive sense->plan cycle and return detected items.",
        "inputSchema": {
            "type": "object",
            "properties": {"dry_run": {"type": "boolean", "default": True}},
        },
    },
    {
        "name": "harness_memory_recall",
        "description": "Search unified memory (FTS5 + optional vector) for prior context.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "harness_memory_remember",
        "description": "Store a durable memory record with tags.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "kind": {"type": "string", "default": "note"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["text"],
        },
    },
    {
        "name": "harness_integration_status",
        "description": "Return the live health matrix for all 63 registered integrations.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "harness_integration_self_test",
        "description": "Run a real self-test for one integration id.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "harness_approvals",
        "description": "List, approve or reject pending proactive actions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["list", "approve", "reject"]},
                "id": {"type": "string"},
                "actor": {"type": "string", "default": "agent"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "harness_governance_snapshot",
        "description": "Budget, kill switch, trust tiers and audit chain status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "harness_kill_switch",
        "description": "Pause or resume autonomous acting for the whole harness.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paused": {"type": "boolean"},
                "reason": {"type": "string"},
                "actor": {"type": "string", "default": "agent"},
            },
            "required": ["paused"],
        },
    },
]


class A2ABridge:
    """Thin A2A client over the A2A adapter so other harness code can delegate tasks."""

    def __init__(self, adapter: Any) -> None:
        self.adapter = adapter

    async def send(self, text: str) -> AdapterResult:
        return await self.adapter.run("send", text=text)

    async def card(self) -> AdapterResult:
        return await self.adapter.probe()


def mcp_manifest(endpoint: str) -> dict[str, Any]:
    """The registration block Hermes writes into HERMES_HOME/mcp.json."""
    return {
        "mcpServers": {
            "harness": {
                "type": "streamable-http",
                "url": f"{endpoint.rstrip('/')}/mcp",
                "description": "Proactive AI Agent Harness tools",
            }
        },
        "tools": [tool["name"] for tool in TOOLS],
    }


class ToolDispatcher:
    """Executes harness tool calls for both MCP and HTTP; runtime objects injected."""

    def __init__(self, harness: Any) -> None:
        self.harness = harness

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        try:
            if name == "harness_proactive_tick":
                cycle = await self.harness.proactive.tick(dry_run=bool(args.get("dry_run", True)))
                return {"ok": True, "result": cycle}
            if name == "harness_memory_recall":
                rows = self.harness.memory.recall(
                    str(args.get("query", "")), int(args.get("limit", 10))
                )
                return {"ok": True, "result": [r.as_dict() for r in rows]}
            if name == "harness_memory_remember":
                memory_id = self.harness.memory.remember(
                    str(args.get("text", "")),
                    kind=str(args.get("kind", "note")),
                    tags=list(args.get("tags") or []),
                )
                return {"ok": True, "result": {"id": memory_id}}
            if name == "harness_integration_status":
                return {"ok": True, "result": self.harness.supervisor.snapshot()}
            if name == "harness_integration_self_test":
                result = await self.harness.supervisor.self_test(str(args.get("id", "")))
                return {"ok": bool(result.get("ok")), "result": result}
            if name == "harness_approvals":
                return self.harness.proactive.approvals_tool(args)
            if name == "harness_governance_snapshot":
                return {"ok": True, "result": self.harness.governance.snapshot()}
            if name == "harness_kill_switch":
                actor = str(args.get("actor", "agent"))
                self.harness.governance.set_paused(
                    bool(args.get("paused")), str(args.get("reason", "")), actor
                )
                return {"ok": True,
                        "result": self.harness.governance.kill_switch.read().as_dict()}
        except Exception as exc:  # noqa: BLE001 - the bridge must never crash its caller
            return {"ok": False, "state": str(HealthState.DEGRADED),
                    "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": False, "error": f"unknown tool {name!r}"}
