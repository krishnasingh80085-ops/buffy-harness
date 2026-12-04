#!/usr/bin/env python3
"""Register the harness as a workspace-scoped MCP server in HERMES_HOME/config.yaml.

Idempotent and comment-preserving: only the top-level ``mcp_servers`` block is rewritten, and
only when the registered entry differs from the desired one. Nothing outside HERMES_HOME is
touched, so a system Hermes install is never affected.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

BEGIN = "# Workspace harness MCP server (additive: exposes harness tools to Hermes Agent).\n"
HEADER = BEGIN + "# Talks JSON-RPC to the harness gateway; started on demand by Hermes over stdio.\n"


def desired_entry(workspace: Path) -> dict:
    scripts = workspace / ".venvs" / "core" / ("Scripts" if sys.platform == "win32" else "bin")
    python = scripts / ("python.exe" if sys.platform == "win32" else "python")
    home = workspace / ".hermes_home"
    return {
        "command": str(python),
        "args": ["-m", "harness.mcp_servers.stdio"],
        "cwd": str(workspace),
        "env": {
            "PYTHONPATH": str(workspace),
            "HARNESS_GATEWAY_URL": "http://127.0.0.1:9221",
            "HERMES_HOME": str(home),
        },
        "connect_timeout": 30,
        "timeout": 120,
        "lazy": False,
    }


def split_top_level(text: str, key: str) -> tuple[str, str]:
    """Return (before, block+after) split at the top-level ``key:`` line."""
    lines = text.splitlines(keepends=True)
    start = None
    for index, line in enumerate(lines):
        if line.startswith(f"{key}:"):
            start = index
            break
    if start is None:
        return text, ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line and not line[0].isspace() and not line.startswith("#") and ":" in line:
            end = index
            break
    return "".join(lines[:start]), "".join(lines[start:end]), "".join(lines[end:])


def render(entry: dict) -> str:
    body = yaml.safe_dump(
        {"mcp_servers": {"harness": entry}},
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )
    return HEADER + body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    workspace = Path(args.workspace).resolve()
    home = workspace / ".hermes_home"
    config_path = home / "config.yaml"
    entry = desired_entry(workspace)

    if not config_path.is_file():
        print(f"error: {config_path} does not exist; run `hermes doctor` once first", file=sys.stderr)
        return 1

    text = config_path.read_text(encoding="utf-8")
    document = yaml.safe_load(text) or {}
    current = (document.get("mcp_servers") or {}).get("harness")
    if current == entry:
        print(f"harness MCP server already registered in {config_path}")
        return 0

    print(f"registering harness MCP server in {config_path}")
    print(f"  command: {entry['command']} -m harness.mcp_servers.stdio")
    if args.dry_run:
        print(render(entry))
        return 0

    document["mcp_servers"] = {**(document.get("mcp_servers") or {}), "harness": entry}
    stripped = "\n".join(
        line for line in text.splitlines()
        if not line.startswith("# Workspace harness MCP server")
        and not line.startswith("# Talks JSON-RPC")
    )
    if "mcp_servers:" not in stripped:
        updated = stripped.rstrip("\n") + "\n\n" + render(entry)
    else:
        before, _old, after = split_top_level(stripped, "mcp_servers")
        block = render(entry) if len(document["mcp_servers"]) == 1 else yaml.safe_dump(
            {"mcp_servers": document["mcp_servers"]}, sort_keys=False, default_flow_style=False
        )
        updated = before.rstrip("\n") + "\n" + block + (("\n" + after) if after.strip() else "")

    config_path.write_text(updated, encoding="utf-8")
    parsed = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if (parsed.get("mcp_servers") or {}).get("harness") != entry:
        print("error: verification failed after write", file=sys.stderr)
        return 1
    print("verified: config.yaml parses and mcp_servers.harness matches")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
