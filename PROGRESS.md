# Harness Progress

Proactive AI Agent Harness layered on an isolated clone of `NousResearch/hermes-agent`.
The Phase-1 gate is `python scripts/verify_ui.py`; it must exit 0 after every phase.

## Invariants

- Upstream `hermes-agent/` stays git-clean. It is never edited.
- `HERMES_HOME=<workspace>/.hermes_home`. The system Hermes (`%LOCALAPPDATA%\hermes`, `~/.hermes`, port 9119) is never touched.
- Ports (loopback only): 9219 Hermes dashboard, 9220 Harness UI, 9221 gateway, 3030 screenpipe.
- No fake success. Every registry entry reports a real runtime state.

## Current state

- Upstream clone at `72568e58`; `git -C hermes-agent status --short` is empty.
- Venvs in `.venvs/`: `core` (Python 3.14, Hermes editable with `--no-deps` because of the Pillow pin conflict), `ml-perception`, `orchestration`, `evals`.
- Bootstrap and dev scripts: `scripts/bootstrap.sh|ps1` (`--skip-deps` is idempotent), `scripts/dev.sh|ps1`.
- `.env.example` has 59 keys, including all 30 `requires` variables from the registry. A local `.env` exists (not committed; the workspace root is not a git repo) and carries the loopback values below plus `HARNESS_ADAPTER_TIMEOUT=20`.
- `.env` loopback values: `LITELLM_BASE_URL`, `LITELLM_API_KEY` (local master key), `OPA_URL`, `PROMETHEUS_URL`, `PREFECT_API_URL`, `ARCHIVEBOX_URL`, `TEMPORAL_ADDRESS`, `CELERY_BROKER_URL`, `NEO4J_URI`, `IMMUDB_ADDRESS`, `CALDAV_URL`, `SCREENPIPE_URL=http://127.0.0.1:3030`.
- `HARNESS_ADAPTER_TIMEOUT` is 20 s (was 8 s). The LangGraph probe runs a real compile-and-invoke in the orchestration venv, and with screenpipe recording it touched 8.03 s once; the wider budget keeps that check from flaking into a false `degraded`.
- `docker-compose.services.yml`: 11 services on loopback ports with healthchecks. All 11 are running and healthy (see Docker status below).
- Compose fixes made earlier: `archivebox` pinned to `archivebox/archivebox:0.7.2` (0.8.5 is not on Docker Hub); `immudb` healthcheck uses `immuadmin -a 127.0.0.1 -p 3322 status`; Temporal moved off SQLite to a new `temporal-postgres` service (postgres:16-alpine, volume `temporal-pg-data`) with `DB: postgres12`, because `temporalio/auto-setup:1.25.2` does not support SQLite; Temporal healthcheck uses `tctl --address $(hostname -i | cut -d' ' -f1):7233 cluster health`.
- Config files: `harness/observability/prometheus.yml`, `harness/orchestration/litellm.config.yaml`, `harness/governance/policies/trust.rego`.
- Skills `proactive-harness` and `integration-health` are enabled. `scripts/register_mcp.py` registers the MCP server (idempotent). `hermes mcp test harness` reports Connected with 8 tools.
- Registry: 63 entries across productivity 17, perception 11, memory-retrieval 9, orchestration 8, observability 7, protocols 6, governance 5.
- Latest health sweep (`POST /api/integrations/sweep`, Dec 4 2026, after installing the MSYS2 CLI packages and restarting the 9220 Harness): `active` 57, `ready-needs-config` 6, `sidecar-stopped` 0, `degraded` 0, total 63. The sweep takes about 3 s.
  - `degraded`: none. The earlier `screenpipe` degradation was caused by the health sweep blocking the event loop: `sidecar_probe` ran `subprocess.run` synchronously, so one sweep held the loop for about 83 s and every HTTP probe hit its 8 s `wait_for`.
  - `presidio` and `evidently` timed out in an earlier sweep and recovered on the next one, so these timeouts look flaky.
- Sidecar installs: `dspy` (3.5.0) and `routellm` (0.2.0) were installed separately after the orchestration group install failed. The ml-perception and evals groups installed.
- `.venvs/evals` pins `pandas<3`. Evidently 0.7.23 pulled in pandas 3.1.2, which failed to import. `scripts/bootstrap.sh` now pins it too. The orchestration venv needs Python 3.13 (NumPy has no Windows wheel for 3.14). `bootstrap.sh` now builds it on 3.13 (`find_python313`, or `ORCH_PYTHON`).

- Dev stack: `scripts/dev.sh|ps1` now start the A2A echo agent on 9999 (`scripts/a2a_echo_agent.py`) and wait for its agent card, so the `a2a` row survives restarts. Both launchers also append `C:\msys64\usr\bin` and `C:\msys64\ucrt64\bin` to PATH (appended, never prepended, so MSYS2 coreutils cannot shadow Windows tools) so `task` and `sqlcipher` resolve in the Harness process.
- Twenty CRM runs from the official `packages/twenty-docker` compose in `.services/twenty/` (db, redis, server, worker; `/healthz` 200). A workspace was provisioned headlessly by `.services/twenty/provision_workspace.py`, and `TWENTY_API_KEY` is set in `.env`; `twenty` is `active`. The bundled healthcheck used `curl`, which the image lacks, so it was switched to a `node` fetch before the worker would start. The Twenty probe now uses `/graphql` (the server does not serve `/api/graphql`).

### Health matrix (verified Dec 4 2026)

| State | Count | Integrations |
|---|---|---|
| active | 57 | see `/api/integrations` (includes screenpipe, 3030 up; sqlcipher and taskwarrior from MSYS2) |
| ready-needs-config | 6 | erpnext, langfuse, mem0, sentry, twilio-python, zammad |
| sidecar-stopped | 0 | none |
| degraded | 0 | none |

`ready-needs-config` means the adapter code and Python package are present, but a required env value, local binary, or running service is missing. None of the 6 is referenced by the harness's own code: they are optional Tier-3 rows registered for the health matrix. The questionnaire in `INTEGRATIONS_CREDENTIALS.md` collects what is needed to move each one to `active`; all six need a service URL plus credentials from you. `sqlcipher` and `taskwarrior` left this group on Dec 4 2026 via MSYS2 packages, not a source build.

### Docker-backed rows, wired to loopback

| Integration | Env var | Value | State |
|---|---|---|---|
| litellm | `LITELLM_BASE_URL` + `LITELLM_API_KEY` | `http://127.0.0.1:4000` | active |
| prefect | `PREFECT_API_URL` | `http://127.0.0.1:4200/api` | active |
| opa | `OPA_URL` | `http://127.0.0.1:8181` | active |
| prometheus | `PROMETHEUS_URL` | `http://127.0.0.1:9090` | active |
| archivebox | `ARCHIVEBOX_URL` | `http://127.0.0.1:8080` | active |
| immudb | `IMMUDB_ADDRESS` | `127.0.0.1:3322` | active |
| temporal | `TEMPORAL_ADDRESS` | `127.0.0.1:7233` | active |
| celery | `CELERY_BROKER_URL` | `redis://127.0.0.1:6379/0` | active |
| graphiti | `NEO4J_URI` | `bolt://127.0.0.1:7687` | active |
| caldav | `CALDAV_URL` + credentials | `http://127.0.0.1:5232` | active |
| mcp-servers | `.hermes_home/mcp.json` | harness gateway `http://127.0.0.1:9221/mcp` | active |

Local installs that moved rows to `active` without secrets: `sqlite-vec` (0.1.9, `.venvs/core`), `pygit2` (1.21.0, `.venvs/core`), `promptfoo` (0.127.0, `~/.local/npm` + `~/bin` wrapper), `delta` (0.23.0, `~/bin`), `himalaya` (3.0.0, `~/bin`), `caldav` (3.7.0, `.venvs/core`), `screenpipe` (0.4.59, `~/.local/npm` + `~/bin` wrapper, recording on 3030). `C:\Users\krish\bin` was added to the user PATH so PowerShell launches resolve the binaries too.

## Docker status

Docker Desktop 29.10.1, Compose v5.8.1. `docker compose -f docker-compose.services.yml ps` shows all 11 services running and healthy:

| Service | Port (loopback) | State |
|---|---|---|
| archivebox | 8080 | healthy |
| radicale | 5232 | healthy |
| immudb | 3322 | healthy |
| litellm | 4000 | healthy |
| neo4j | 7474 / 7687 | healthy |
| opa | 8181 | healthy |
| prefect | 4200 | healthy |
| prometheus | 9090 | healthy |
| redis | 6379 | healthy |
| temporal | 7233 | healthy |
| temporal-postgres | internal | healthy |

Note: this status was checked in the current session. Docker has not been checked after a Windows restart.

## Screenpipe

- Installed from the `screenpipe` npm package (0.4.59), which fetched the native binary; launched with `screenpipe record --port 3030`.
- `screenpipe status`: recording normally, 1 monitor, 2 audio devices, `last frame now`, `last audio now`.
- `/health` returns HTTP 200; the row is `active`. Log: `.harness_screenpipe.log`.
- It records the screen and audio into `~/.screenpipe/db.sqlite`, so it stays running only while you want that.
- Lifecycle: screenpipe is a child of the `dev.sh` / `dev.ps1` shell. It stops when that shell exits (Ctrl+C or closing the terminal). It is not detached, so it does not survive the stack.

## Dev stack

- `scripts/dev.sh` readiness now waits for all three surfaces: 9219 `/`, 9220 `/api/health`, 9221 `/health`.
- The fixed 90 s limit is replaced by `HARNESS_READY_TIMEOUT` (default 240 s). Cold Windows imports of the UI and gateway took about 75 s, which was close to the old limit.
- `dev.sh` sets `HARNESS_WORKSPACE` with `cygpath -w`, which fixed a mangled registry path.
- Last run: all three returned HTTP 200 at about 75 s. `/api/health` reports `hermes.reachable: true`.

## Phases

| Phase | Scope | Status |
|---|---|---|
| 0 | Clone, core venv, dashboard on 9219 | done |
| 1 | `harness/core`, registry, Harness UI on 9220, `verify_ui.py` gate | done (24 passed, 0 failed, 0 skipped) |
| 2 | Proactive loop, approval queue with diffs, kill switch | done |
| 3 | Governance: budget, RBAC, PII filter, SQL guard, audit hash chain, trust tiers | done |
| 4 | Memory facade and retrieval adapters | adapters registered; health states reported |
| 5 | Orchestration adapters and sidecar venv | `langgraph`, `crewai`, `dspy`, `routellm` active (orchestration venv on Python 3.13) |
| 6 | Perception adapters | sidecar venv installed; `screenpipe` active and recording on 3030 |
| 7 | Productivity and vertical adapters | adapters registered; Docker-backed rows active, external ones `ready-needs-config` until configured |
| 8 | MCP server, A2A card, Textual TUI, eval harness, tests | done for the in-repo surface |

## Last verification

- The Playwright DOM render check is part of `verify_ui.py`.
- Latest gate run after the probe simplification: `scripts/verify_ui.py` exit 0; 24 passed, 0 failed, 0 skipped. The run covers MCP initialize, tools/list (8 tools), `harness_integration_status` (63 integrations), the A2A card, the Textual approval client and the Playwright DOM render (7 stat cards).
- `pytest tests/test_proactive.py tests/test_adapter_contract.py -q`: exit 0, 22 passed.
- Earlier snapshot (superseded; before the clean `scripts/dev.sh` restart on Dec 4 2026): three consecutive sweeps after the screenpipe install showed `active` 54, `ready-needs-config` 9, `sidecar-stopped` 0, `degraded` 0. Current counts are 57/6 (see the health matrix above).
- Local services added this session: `a2a` (official `a2a-sdk` echo agent on 127.0.0.1:9999, real agent card) and `home-assistant` (Docker `ghcr.io/home-assistant/home-assistant:stable` on 127.0.0.1:8123, onboarded with a long-lived token stored in `.env`).
- One real tick before screenpipe started (`POST /api/proactive/tick`, `dry_run: false`): 0 observations, 0 new proposals, 0 degradation proposals.
- One real tick with screenpipe recording and `active`: 17 observations, all 17 suppressed, 0 new proposals, 0 degradation proposals. The dedupe on `payload.key` keeps the queue quiet once a state is already on record.
- The 7 stale degradation proposals (including `p-3dba6e0197`, "Integration degraded: screenpipe") were rejected with a note; the remaining 19 pending proposals are informational `integration-recovered:*` rows.
- `langgraph` probe: `ok=True`, state `ACTIVE`. It runs `sidecar_probe` first, then a compile-and-invoke check, so a module that is present but fails to compile reports `degraded`.
- `scripts/verify_registry.py --self-test`: exit 0; 16 checks, 0 failed (run before the sidecar install).
- `git -C hermes-agent status --short`: empty.

## Fixes made in the last session

- Health sweep: `sidecar_probe` and `run_sidecar` ran `subprocess.run` inline, blocking the event loop for about 83 s per sweep and causing false `degraded` states. Both are now async and run in worker threads via `asyncio.to_thread`, with presence located by `find_spec` rather than a full import. A sweep now takes about 3 s instead of 83 s.
- `screenpipe` status: when `SCREENPIPE_URL` is unset and the probe fails, `ScreenpipeAdapter.probe` reports `ready-needs-config` ("screenpipe not running; start it or set SCREENPIPE_URL") instead of `degraded`, so a setup gap no longer raises a degradation proposal.
- `IntegrationSensor.sense` no longer raises `KeyError: 'name'` when a snapshot row omits `name`; it falls back to `id`. A regression test covers it against a real supervisor snapshot.
- `ArchiveBoxAdapter.probe` probes the server root instead of the nonexistent unauthenticated `/api/v1/core/` route (which returned 404).
- Governance gate: `may_act` passed a role name as the principal, so RBAC fell back to `operator`. It now resolves the role explicitly.
- Trust promotion: each tier promotion needs its own window of `promote_after` approved successes; the counter resets after each promotion.
- SQL guard: tautology-style statements (`OR 1=1`) are refused.
- Supervisor snapshot: status and detail fall back to spec states, with `not yet probed` as the detail before a probe.
- Test fixes: the PII scrub test now uses credential-like keys, because `scrub_env` only drops `KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL` keys. The matrix test uses the real key set.

## Known limitations

- Verified: all 11 compose services are running and healthy (see Docker status).
- Not verified: a cold Windows restart with the WSL features (`Microsoft-Windows-Subsystem-Linux`, `VirtualMachinePlatform`) enabled. Docker has not been checked after a reboot.
- Not verified: the `scripts/bootstrap.sh` 3.13 path has only been syntax-checked (`bash -n`). It was not run end-to-end on a fresh checkout.
- Not verified: 6 `ready-needs-config` integrations (erpnext, langfuse, mem0, sentry, twilio-python, zammad). `screenpipe` is `active` while port 3030 is up and reports ready-needs-config when it is down. Twilio is SaaS-only; the other service rows need heavy self-hosted stacks with first-run setup; mem0's self-hosted server exposes a different API than the adapter expects. `sqlcipher` (4.20.0) and `taskwarrior` (3.6.0) are `active` after a live encrypted roundtrip and `task --version` both passed. See `INTEGRATIONS_CREDENTIALS.md`.
- Partly verified: sidecar health checks prove the module is located in its venv (plus the LangGraph compile check); live ML behaviour is untested. `self_test` performs a real import on demand.
- Playwright and Chromium are installed in `.venvs/core`, and the browser DOM check runs in `verify_ui.py`.
- The workspace dev stack must be started with `scripts/dev.sh`. Allow up to 240 s for all three ports; `verify_ui.py` needs them up first.
- Not verified: `scripts/dev.ps1` now waits 240 s on all three ports, matching `dev.sh`. It is parse-checked only, not run.

- 2026-12-04: `scripts/dev.ps1` relaunch from clean stop; sqlcipher and taskwarrior active via PATH change (sweep 57 active / 6 ready-needs-config). `./.venvs/core/Scripts/python.exe scripts/verify_ui.py` exit code 0 (24 passed, 0 failed, 0 skipped). Log: .harness_state/verify_ui_dev_ps1.log.
- 2026-12-04: MSYS2 PATH block in `scripts/dev.sh` and `scripts/dev.ps1` collapsed to one append guarded by the MSYS2 root; both launchers resolve `task` 3.6.0 and `sqlcipher` from it. `scripts/bootstrap.sh --skip-clone --skip-deps` exit 0: orchestration Python 3.13.15 found via the uv fallback (`python3.13` absent, `py -3.13` unavailable), venv-version gate fixed (`python -m venv` writes `version = 3.13.15`, not `version_info`), creation branch re-tested by moving the real venv aside and restoring it. Logs: `.harness_state/bootstrap_313.log`, `.harness_state/bootstrap_313_create.log`.
- 2026-12-04: launched the stack with `scripts/dev.ps1`; all five surfaces 200, sweep 57 active / 6 ready-needs-config. Walked every surface: integrations sweep + self-tests, approvals (approved one proposal, executed + audited), dry-run tick, evals 9/9, memory write/recall, router preview, kill switch pause/resume, audit chain verified, webhook -> staged diff -> approval, MCP tools/list+tools/call, A2A message/send, Hermes dashboard embed. Fixed while walking: evals panel read `data.result` instead of `data.suite`; Hermes reachability checked `ok` instead of `reachable` (false "not reachable" banner over a working embed); `ApprovalQueue` now merges `approvals.json` across processes (webhook proposals were invisible to the UI and could be clobbered); static assets/`/` send `Cache-Control: no-cache` with `app.js?v=2`. `verify_ui.py` exit 0 (24/0/0). Incident: a manual `python -m harness.ui.server` start bypassed the launcher env and used `%LOCALAPPDATA%\hermes`, writing `state/`, `channel_directory.json`, `gateway_state.json`, `cron/` there at 22:41; relaunched through `scripts/dev.ps1`, HERMES_HOME verified back inside the workspace.
- 2026-12-04: attention weights + autonomy. `harness/proactive/weights.py` scores every observation 0–10: category base (bills 10, security 9, work 7, calendar 5, integration 4, inbox 3, maintenance 2, sales 1, marketing 0) plus frequency from repeat attention plus approval/rejection engagement, decayed over quiet days to the category floor. Weight 0 is dropped, below `HARNESS_AUTONOMY_WEIGHT` (6.0) files an approval, at or above it the loop executes itself (kill switch, RBAC `run`, budget still gate it). Cadence follows weight: 30 min at ≥9, 1 h at ≥6, 3 h at ≥3, 6 h below. `WorkspaceSensor` watches git repos under `HARNESS_WATCH_PATHS`; `review-workspace` writes a TODO/dirty-tree/commit report to `.harness_state/outbox/reviews/` without editing the repo. UI shows weights in the feed, approval cards and a weights panel; `GET /api/proactive` exposes `priority`. Fixed while verifying: blank `HARNESS_*` values in `.env` resolved to the cwd (`registry not found`); `DiffManager.list` parsed `cs-*.backup.json` as a change set (`KeyError: 'id'` broke `/api/overview` and `/api/governance` after the first applied change). Verified: pytest 75 passed; `verify_ui.py` 25 passed / 0 failed / 0 skipped on the live stack; fresh-clone cycle with three inbox files dropped the marketing mail (weight 0), auto-executed the bill (10.0) and the repo review (7.0), and left cold sales (1.0) and disk (2.0) for approval.
- 2026-12-04: tightened autonomy. Unclassified observations now default to `unknown` in `harness/proactive/weights.py` (base 2, approval) instead of `work` (7, autonomous); only explicit work signals reach the autonomy tier, and timers without a category also default to unknown. Staged file changes can never run autonomously: the engine routes any proposal with a change set to approval even at weight 10, the gate reports `file_changes_need_approval`, and `ApprovalQueue.execute` raises `PermissionError` for an `autonomy` actor carrying a change set. Verified: pytest 79 passed; live stack `verify_ui.py` 25 passed / 0 failed / 0 skipped; a fresh webhook inbox item now scores `unknown` 2.0 and waits as a pending approval instead of executing.
