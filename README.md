# Buffy Harness

A proactive agent harness layered on an isolated clone of
[ `NousResearch/hermes-agent` ](https://github.com/NousResearch/hermes-agent).
It adds a unified web UI (live event feed, approvals, integration matrix,
governance), a webhook / A2A / MCP gateway, and a sense → plan → approve →
act loop, without modifying the upstream clone.

All new code lives in `harness/`, `scripts/`, and `tests/`. The upstream clone
is cloned into `hermes-agent/` by the bootstrap and never edited; the harness
attaches through Hermes' extension points (MCP registry, skills, dashboard).

## Quick start

Requires **Python ≥ 3.11** (3.14 works) and `git`. `uv` is recommended: on
Python 3.14, plain pip cannot resolve hermes-agent (it pins `Pillow==13.0.0`
while `browser-harness` pins `pillow==12.3.0`), so the bootstrap installs
Hermes via `uv` with the override.

### 1. Bootstrap (first run)

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File scripts/bootstrap.ps1
```

bash / Git Bash:

```bash
bash scripts/bootstrap.sh
```

This clones hermes-agent at the pinned ref (`72568e58`), creates the virtual
environments in `.venvs/` (`core`, `ml-perception`, `orchestration`, `evals`),
installs Hermes and the adapter dependencies, creates the workspace
`HERMES_HOME`, installs the harness skills, and registers the harness MCP
server.

Useful flags: `-SkipClone` / `--skip-clone` (reuse an existing hermes-agent),
`-SkipDeps` / `--skip-deps` (create venvs only), `-WithHeavy` / `--with-heavy`
(install the sidecar venv dependencies), `-Verify` / `--verify` (run the gates
after bootstrapping). The orchestration sidecar needs Python 3.13 (found via
`python3.13`, the `py` launcher, or `uv`).

### 2. Launch the stack

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev.ps1
```

```bash
bash scripts/dev.sh
```

This starts the supervised stack and waits for every surface to answer:

| Address | Service |
| --- | --- |
| `127.0.0.1:9219` | Native Hermes dashboard (`hermes dashboard`) |
| `127.0.0.1:9220` | Harness unified UI (proactive feed, approvals, matrix, governance) |
| `127.0.0.1:9221` | Gateway: webhooks, A2A agent card, MCP JSON-RPC at `/mcp` |
| `127.0.0.1:9999` | Local A2A echo agent |
| `127.0.0.1:3030` | screenpipe recorder (only when `npx` is on PATH) |

Everything binds loopback only. Ports are overridable via `HARNESS_HERMES_PORT`,
`HARNESS_UI_PORT`, `HARNESS_GATEWAY_PORT`. Open the UI at
`http://127.0.0.1:9220`. Press Ctrl+C to stop the processes the launcher
started. The Hermes dashboard refuses a second instance per host, so if one is
already running the launcher reuses it.

### 3. Verify

```bash
./.venvs/core/Scripts/python.exe scripts/verify_ui.py
./.venvs/core/Scripts/python.exe scripts/verify_registry.py --self-test
./.venvs/core/Scripts/python.exe -m pytest tests/
```

`verify_ui.py` checks the dashboard and UI on their ports, every tab's API, the
WebSocket feed (including a gateway webhook reaching the UI process),
MCP initialize/list/call, the A2A agent card, and that every integration
reports one of the legal health states. Its targets are overridable with
`--ui`, `--gateway`, `--dashboard`. Exit code 0 means every executed check
passed. The Playwright DOM check reports `SKIP` (not pass) when Playwright is
not installed.

## HERMES_HOME isolation

The system-wide Hermes install (`~/.hermes`, `%LOCALAPPDATA%\hermes`, port
9119) is **never read or modified**. Both bootstrap and launch scripts force:

- `HERMES_HOME=<workspace>/.hermes_home`
- `HARNESS_WORKSPACE=<workspace>`

...and the launchers refuse to start if `HERMES_HOME` resolves outside the
workspace. Always launch through `scripts/dev.ps1` / `scripts/dev.sh` rather
than running the UI or gateway modules directly: a direct start can pick up a
system Hermes home and write state there. To run a process by hand, first
export both variables pointing inside your checkout. State, logs, approvals,
and the event journal all live under `<workspace>/.harness_state/`.

## Configuration

Copy the template and fill in only what you use — every variable is optional,
and unset integrations report `ready-needs-config` instead of pretending to be
healthy:

```bash
cp .env.example .env
```

See `.env.example` for ports, the daily spend ceiling, the webhook token, and
the optional Tier-3 service URLs (`docker-compose.services.yml` starts those).
Never commit `.env`.

## Layout and docs

| Path | What |
| --- | --- |
| `harness/` | Core, proactive loop, governance, memory, orchestration, the 63 integration adapters, MCP servers, UI, gateway |
| `harness/registry.yaml` | The 63-integration registry (tiers, health, `requires`) |
| `scripts/` | `bootstrap.*`, `dev.*`, `verify_ui.py`, `verify_registry.py`, `register_mcp.py` |
| `tests/` | Unit and integration tests |
| `ARCHITECTURE.md` | Ports, module map, tiers, data flow, governance |
| `PROGRESS.md` | Dated log of what was built and verified |
| `INTEGRATIONS_CREDENTIALS.md` | Which integrations need credentials and why |

Health states are exactly `active`, `ready-needs-config`, `sidecar-stopped`,
`degraded`, `disabled`. Nothing reports success it did not verify.

## Notes on runtime files (all git-ignored)

`.env`, `.venvs/`, `.hermes_home/`, `.harness_state/`, `.services/`, logs, and
`hermes-agent/` (the nested upstream clone) are excluded from this repo. A
fresh clone must run the bootstrap to recreate them.
