"""Entrypoint for the Harness Unified Web UI (default 127.0.0.1:9220)."""

from __future__ import annotations

import argparse

import uvicorn

from harness.ui.app import app


def main() -> int:
    parser = argparse.ArgumentParser(description="Proactive AI Agent Harness UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9220)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("refusing to bind a non-loopback address")
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level,
                ws_ping_interval=20, ws_ping_timeout=20)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
