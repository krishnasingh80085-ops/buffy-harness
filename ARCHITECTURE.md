# Architecture

The Proactive AI Agent Harness is a layer on top of an isolated, unmodified clone of
`NousResearch/hermes-agent` (`hermes-agent/`). All new code lives in `harness/`,
`scripts/` and `tests/`. The upstream clone is never edited; the harness attaches through
Hermes' extension points (MCP registry, skills, plugins, webhooks, `hermes dashboard`).

## Ports (loopback only)

| Address | Service |
|---|---|
| `127.0.0.1:9219` | Native Hermes dashboard (`hermes dashboard`) |
| `127.0.0.1:9220` | Harness unified UI (proactive feed, approvals, integration matrix, governance panel) |
| `127.0.0.1:9221` | Gateway: webhooks, A2A agent card, MCP JSON-RPC at `/mcp` |

The system-wide Hermes install (`%LOCALAPPDATA%\hermes`, `~/.hermes`, port 9119) is never used.
`HERMES_HOME` is forced to `<workspace>/.hermes_home`.

## Module map

| Package | Role |
|---|---|
| `harness/core` | Adapter base classes, registry loader, `AdapterSupervisor` (probes, health snapshot), config, audit log, event bus |
| `harness/proactive` | Sense → extract → prioritise → plan → gate → act → verify → learn loop; approval queue and diffs; `service.py` runs the loop |
| `harness/governance` | Kill switch, RBAC, trust tiers, budget meter, PII filter, SQL guard, diff rendering |
| `harness/memory` | Memory facade over retrieval adapters |
| `harness/orchestration` | Model/task routing, work queue, bridge to orchestration sidecars |
| `harness/integrations` | The 63 real adapters, grouped by subsystem (see `harness/registry.yaml`) |
| `harness/mcp_servers` | `http.py` JSON-RPC 2.0 MCP server; `stdio.py` proxy forwarding to `HARNESS_GATEWAY_URL` |
| `harness/ui` | `app.py` (FastAPI Harness UI), `server.py`, `tui.py` (Textual approval client) |
| `harness/evals` | Eval runner and drift checks |
| `harness/runtime.py` | Composition root. `Harness` builds the supervisor, governance, proactive service and UI state |
| `harness/gateway.py` | Gateway app on 9221 |

## Integration tiers

Each registry entry declares its tier. Adapter classes do not set `tier`; `AdapterSupervisor._build()`
injects `tier`, `id`, `capability` and `requires` from `harness/registry.yaml`.

- **Tier 1, in-process.** Pure Python libraries in the `core` venv (for example trafilatura, sqlglot, apscheduler).
- **Tier 2, sidecar.** Isolated venvs `.venvs/ml-perception`, `.venvs/orchestration`, `.venvs/evals`, or Node. Reported `sidecar-stopped` when not running.
- **Tier 3, external.** Services, CLIs or SDKs reached over the network. `docker-compose.services.yml` describes them on loopback ports; `.env.example` lists their variables. Health is a live check.

Health states are exactly: `active`, `ready-needs-config`, `sidecar-stopped`, `degraded`, `disabled`.
Before the first probe, an entry with `requires` reports `ready-needs-config`, otherwise `active`.
An adapter that is not implemented reports `disabled`. No adapter reports success it did not verify.

## Data flow

1. **Sense.** `proactive/sensors.py` reads sources (calendar, mail, system, webhooks).
2. **Plan and gate.** `proactive/engine.py` produces proposals. `Governance.may_act` checks in this order: kill switch → RBAC → trust tier → budget.
3. **Approve.** Proposals needing approval go to `proactive/approvals.py` and the approval/diff queue in the UI and TUI.
4. **Act and verify.** Approved actions run through adapters. Each action is written to the hash-chained audit log in `core/audit.py`.
5. **Learn.** `governance/trust.py` promotes a tier only after its own window of `promote_after` approved successes. A promotion resets the counter.

## Governance

- Trust tiers: `observe` → `propose` → `act-with-approval` → `act-freely`. New actors start at `propose`.
- RBAC: `governance/rbac.py` permission matrix. The `viewer` role has only `read`.
- PII filter: redacts content and drops credential-looking environment keys (`KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL`).
- SQL guard: refuses write and tautology-style statements (for example `OR 1=1`).
- Global kill switch: halts all actions from the Harness UI.

## MCP and skills

- `scripts/register_mcp.py` registers the `harness` MCP server with the Hermes MCP registry (idempotent). `hermes mcp test harness` lists 8 tools.
- Skills `proactive-harness` and `integration-health` are installed into `.hermes_home` and enabled.
- The MCP transport is hand-rolled JSON-RPC 2.0 over HTTP at `/mcp`. The stdio proxy forwards requests to the gateway.

## Verification

- `scripts/verify_ui.py`: Phase gate. Checks all three ports, the MCP and A2A endpoints, and the Textual client. Playwright DOM rendering is reported as SKIP when Playwright is not installed.
- `scripts/verify_registry.py --self-test`: checks the 63-entry registry and the adapter contract.
- `pytest tests`: unit and integration tests for core, governance, UI, adapters and MCP.
