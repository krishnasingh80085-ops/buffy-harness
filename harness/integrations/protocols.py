"""Protocol, agent-framework and MCP integrations."""

from __future__ import annotations

import json
from typing import Any

from harness.core.adapters import AdapterResult, HealthState, IntegrationAdapter
from harness.integrations import _util as u


class A2AAdapter(IntegrationAdapter):
    """Tier 3: A2A JSON-RPC agent client against a remote agent card."""

    requires = ("A2A_ENDPOINT",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["A2A_ENDPOINT"])
        if missing:
            return missing
        base = u.env("A2A_ENDPOINT").rstrip("/")
        headers = {"A2A-Version": "0.2"}
        if u.env("A2A_TOKEN"):
            headers["Authorization"] = f"Bearer {u.env('A2A_TOKEN')}"
        result = await u.http_probe(
            f"{base}/.well-known/agent-card.json", headers=headers, expect_json=True
        )
        if result.ok:
            result.detail = f"agent card: {result.data.get('name', 'unnamed')}"
        return result

    async def action_send(self, text: str = "", **_: Any) -> AdapterResult:
        base = u.env("A2A_ENDPOINT").rstrip("/")
        if not text:
            return AdapterResult(False, HealthState.DEGRADED, "text is required")
        headers = {"A2A-Version": "0.2", "Content-Type": "application/json"}
        if u.env("A2A_TOKEN"):
            headers["Authorization"] = f"Bearer {u.env('A2A_TOKEN')}"
        body = {
            "jsonrpc": "2.0",
            "id": "harness-1",
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "parts": [{"kind": "text", "text": text}],
                    "messageId": "harness-" + str(abs(hash(text))),
                }
            },
        }
        result = await u.http_probe(f"{base}/", headers=headers, method="POST",
                                    json_body=body, expect_json=True)
        if isinstance(result.data, dict) and result.data.get("error"):
            return AdapterResult(False, HealthState.DEGRADED, str(result.data["error"]))
        return result


class MCPSDKAdapter(IntegrationAdapter):
    """Tier 1: official MCP Python SDK, used to build workspace MCP servers."""

    async def probe(self) -> AdapterResult:
        return u.in_process("mcp", package="mcp")

    async def self_test(self) -> AdapterResult:
        try:
            from mcp import types

            tool = types.Tool(
                name="harness_selftest",
                description="harness self-test tool",
                inputSchema={"type": "object", "properties": {}},
            )
            if tool.name != "harness_selftest":
                raise AssertionError("tool construction failed")
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        return AdapterResult(True, HealthState.ACTIVE, "MCP Tool schema validated")


class MCPServersAdapter(IntegrationAdapter):
    """Tier 3: the MCP servers Hermes itself registers in HERMES_HOME/mcp.json."""

    async def probe(self) -> AdapterResult:
        path = self.config.hermes_home / "mcp.json"
        if not path.is_file():
            return AdapterResult(
                False, HealthState.READY_NEEDS_CONFIG,
                f"no MCP registry at {path.name}; add servers via `hermes mcp add`",
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            return AdapterResult(False, HealthState.DEGRADED, f"invalid mcp.json: {exc}")
        servers = data.get("mcpServers", data) if isinstance(data, dict) else {}
        return AdapterResult(
            True, HealthState.ACTIVE, f"{len(servers)} MCP server(s) registered",
            data={"servers": sorted(servers)},
        )

    async def action_list(self, **_: Any) -> AdapterResult:
        return await self.probe()


class CrewAIAdapter(IntegrationAdapter):
    """Tier 2: CrewAI specialist sub-agents in the orchestration worker venv."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("orchestration", "crewai")

    async def self_test(self) -> AdapterResult:
        result = await u.run_sidecar(
            "orchestration",
            "import json,sys\n"
            "try:\n"
            "    from crewai import Agent\n"
            "    print(json.dumps({'agents': Agent.__name__}))\n"
            "except Exception as e:\n"
            "    print(json.dumps({'error': f'{type(e).__name__}: {e}'}))\n",
        )
        if result.ok and isinstance(result.data, dict) and result.data.get("error"):
            return AdapterResult(False, HealthState.DEGRADED, result.data["error"])
        return result


class LangGraphAdapter(IntegrationAdapter):
    """Tier 2: LangGraph DAGs with explicit recursion ceilings."""

    _COMPILE_CHECK = (
        "from langgraph.graph import StateGraph, END\n"
        "from typing import TypedDict\n"
        "class S(TypedDict):\n"
        "    n: int\n"
        "g = StateGraph(S)\n"
        "g.add_node('step', lambda s: {'n': s.get('n',0)+1})\n"
        "g.set_entry_point('step')\n"
        "g.add_edge('step', END)\n"
        "app = g.compile()\n"
        "out = app.invoke({'n': 0}, config={'recursion_limit': 25})\n"
        "assert out == {'n': 1}, out\n"
    )

    async def probe(self) -> AdapterResult:
        # Active only after a real graph compiles and runs in the worker venv.
        present = await u.sidecar_probe("orchestration", "langgraph")
        if not present.ok:
            return present
        result = await u.run_sidecar("orchestration", self._COMPILE_CHECK)
        if not result.ok:
            return AdapterResult(
                ok=False,
                state=HealthState.DEGRADED,
                detail=f"langgraph compile check failed: {result.detail}",
            )
        return AdapterResult(
            ok=True, state=HealthState.ACTIVE, detail="langgraph graph compiled and ran"
        )

    async def action_compile(self, **_: Any) -> AdapterResult:
        return await u.run_sidecar("orchestration", self._COMPILE_CHECK)


class DSPyAdapter(IntegrationAdapter):
    """Tier 2: DSPy style-matched drafting programs."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("orchestration", "dspy")
