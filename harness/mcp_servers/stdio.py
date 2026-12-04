"""Stdio MCP server that forwards JSON-RPC to the running harness gateway.

Lets Hermes start the harness as a plain stdio MCP server (`python -m harness.mcp_servers.stdio`)
when a long-lived HTTP process is not running. If the gateway is unreachable it returns a
JSON-RPC error naming the URL, so Hermes shows a failed tool call instead of silence.
"""

from __future__ import annotations

import json
import os
import sys

import httpx

DEFAULT_URL = os.environ.get("HARNESS_GATEWAY_URL", "http://127.0.0.1:9221")


def main() -> int:
    url = DEFAULT_URL.rstrip("/") + "/mcp"
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "parse error"}}), flush=True)
            continue
        try:
            response = httpx.post(url, json=message, timeout=60.0)
            if response.status_code == 202:
                continue
            response.raise_for_status()
            print(json.dumps(response.json()), flush=True)
        except httpx.HTTPError as exc:
            print(json.dumps({
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {
                    "code": -32000,
                    "message": f"harness gateway unreachable at {url}: {type(exc).__name__}: {exc}",
                },
            }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
