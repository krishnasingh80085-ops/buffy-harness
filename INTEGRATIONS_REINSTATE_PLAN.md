# Reinstating the 11 remaining `ready-needs-config` integrations

Verified snapshot (live `POST /api/integrations/sweep`, Dec 4 2026, after the MSYS2 CLI install and a 9220 Harness restart): 63 total, **57 active**, **6 ready-needs-config**, **0 sidecar-stopped**, **0 degraded**. A sweep takes about 3 s.

"Ready-needs-config" means the adapter code and Python package are present, but a required env value, a local binary, or a running service is missing. Nothing below needs code changes.

**Questionnaire: [`INTEGRATIONS_CREDENTIALS.md`](INTEGRATIONS_CREDENTIALS.md).** It lists, per integration, the exact env vars, where to obtain them, what a passing probe proves, and which values you already chose to wire. Put secrets in the local `.env`, never in chat.

## Fixed in this session

- `KeyError: 'name'` in `IntegrationSensor.sense` (`harness/proactive/sensors.py`). The label now falls back to the row `id`, with regression test `test_integration_sensor_runs_against_real_snapshot` in `tests/test_proactive.py`.
- The false `degraded` states and the proposal-per-cycle loop: `sidecar_probe` and `run_sidecar` ran `subprocess.run` inline, so one sweep blocked the event loop for about 83 s and every HTTP probe hit its 8 s `wait_for`. Both are now async, run in worker threads, and locate modules with `find_spec` instead of importing them.
- `screenpipe`: when `SCREENPIPE_URL` is unset and the probe fails, the adapter reports `ready-needs-config` instead of `degraded`, so a setup gap stopped raising degradation proposals.
- `screenpipe` is now installed and recording on `127.0.0.1:3030`, so the row is `active` (`screenpipe status`: 1 monitor, 2 audio devices).
- `HARNESS_ADAPTER_TIMEOUT` raised from 8 s to 20 s: the LangGraph probe compiles and invokes a real graph, and with screenpipe recording it once hit 8.03 s, which would have reported a false `degraded`.
- `archivebox`: probes the server root instead of the nonexistent unauthenticated `/api/v1/core/` route.
- The 7 stale degradation proposals (including `p-3dba6e0197`) were rejected with a note.
- Guessed URLs in `.env` that pointed at dead ports (`HA_URL`, `ERPNEXT_URL`, `TWENTY_URL`, `ZAMMAD_URL`, `LANGFUSE_HOST`) were cleared, so each row now states what is truly missing.

## Group A: running in Docker — wired and active

All 11 compose services are healthy. These rows went `active` from loopback values in the local `.env`:

| Integration | Env var | Value | State |
|---|---|---|---|
| litellm | `LITELLM_BASE_URL` + `LITELLM_API_KEY` | `http://127.0.0.1:4000` + local master key | active |
| prefect | `PREFECT_API_URL` | `http://127.0.0.1:4200/api` | active |
| temporal | `TEMPORAL_ADDRESS` | `127.0.0.1:7233` | active |
| opa | `OPA_URL` | `http://127.0.0.1:8181` | active |
| immudb | `IMMUDB_ADDRESS` | `127.0.0.1:3322` | active |
| prometheus | `PROMETHEUS_URL` | `http://127.0.0.1:9090` | active |
| archivebox | `ARCHIVEBOX_URL` | `http://127.0.0.1:8080` | active |
| graphiti | `NEO4J_URI` | `bolt://127.0.0.1:7687` | active |
| celery | `CELERY_BROKER_URL` | `redis://127.0.0.1:6379/0` | active |
| caldav | `CALDAV_URL` + credentials | `http://127.0.0.1:5232` | active |

Action for the rest of this group: none.

## Group B: needs a value from you (6)

| Integration | Env vars | State |
|---|---|---|
| twilio-python | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | ready-needs-config |
| langfuse | `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` (+ `LANGFUSE_HOST`) | ready-needs-config |
| sentry | `SENTRY_DSN` | ready-needs-config |
| mem0 | `MEM0_BASE_URL` (+ `MEM0_API_KEY` for hosted) | ready-needs-config |
| erpnext | `ERPNEXT_URL`, `ERPNEXT_API_KEY`, `ERPNEXT_API_SECRET` | ready-needs-config |
| zammad | `ZAMMAD_URL`, `ZAMMAD_TOKEN` | ready-needs-config |

## Group C: local installs

Done, rows now `active`: `sqlite-vec` (0.1.9) and `pygit2` (1.21.0) in `.venvs/core`; `promptfoo` (0.127.0, `~/.local/npm` with a `~/bin` wrapper); `delta` (0.23.0) and `himalaya` (3.0.0) in `~/bin`; `caldav` (3.7.0) in `.venvs/core`; `screenpipe` (0.4.59, `~/.local/npm` with a `~/bin` wrapper, recording on 3030); `.hermes_home/mcp.json` registering the live harness gateway at `http://127.0.0.1:9221/mcp`. `C:\Users\krish\bin` was added to the user PATH.

Done via MSYS2, no source build:

| Integration | Install | Result |
|---|---|---|
| sqlcipher | `pacman -S mingw-w64-ucrt-x86_64-sqlcipher` (4.20.0) plus its zlib runtime | `active`; encrypted write/read roundtrip returned `ok` |
| taskwarrior | `pacman -S task` (3.6.0, MSYS2 repo) | `active`; `task --version` exits 0 |

Chocolatey still has neither package, and `winget` is not installed; MSYS2 already existed at `C:\msys64`, so this avoided both source builds.

## Group D: A2A — done

`scripts/a2a_echo_agent.py` runs a real `a2a-sdk` agent on `127.0.0.1:9999` with a live agent card (`name: Harness Echo Agent`, skill `echo`); `A2A_ENDPOINT` is set and the row is `active`.

## Group E: Home Assistant — done

Home Assistant runs in Docker on `127.0.0.1:8123` and was onboarded through `/api/onboarding/users`; a long-lived token was minted over the websocket `auth/long_lived_access_token` command and written to `.env` with `HA_URL`. The row is `active`.

## Plan, in order

1. You give the eight values in `.env` and the local A2A base URL.
2. I restart the 9220 Harness so the process loads them and run `POST /api/integrations/sweep`; only a real probe result flips a row.
3. `sqlcipher` and `taskwarrior` are installed from MSYS2 packages and both rows are `active`; no source build was needed.
4. I re-run `scripts/verify_ui.py` (must exit 0) and update `PROGRESS.md` and the questionnaire with the verified states.

## Not yet verified

- 6 `ready-needs-config` rows remain: erpnext, langfuse, mem0, sentry, twilio-python, zammad. `sqlcipher` and `taskwarrior` are `active` from MSYS2 packages. `screenpipe` is `active` after the `scripts/dev.sh` restart (3030 `/health` 200). `twenty` is `active` (workspace and key provisioned).
- `scripts/bootstrap.sh` 3.13 path has only been syntax-checked (`bash -n`); it was not run end-to-end on a fresh checkout.
- A cold Windows restart with Docker and the WSL features has not been checked.
- Sidecar health checks prove the module is located in its venv (plus the LangGraph compile check); live ML behaviour is untested. `self_test` does a real import on demand.
- `scripts/dev.ps1` is parse-checked only, not run.
- None of the 8 credential-backed rows has been tested against a live service.
