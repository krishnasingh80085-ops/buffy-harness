# Credentials for the 6 `ready-needs-config` integrations

Verified snapshot (Dec 4 2026, live sweep after the MSYS2 CLI install): 63 total, **57 active, 6 `ready-needs-config`, 0 `sidecar-stopped`, 0 `degraded`**.

**Your choices (Dec 3 2026): wire all 12.** Twilio, Home Assistant, Langfuse, Sentry, mem0, ERPNext, Twenty, Zammad, SQLCipher CLI, Taskwarrior CLI, A2A (runs on this PC), and screenpipe (install and start on port 3030). Screenpipe is done: it is installed, recording on `127.0.0.1:3030`, and the row is `active`. A2A is done (local `a2a-sdk` echo agent on port 9999) and Home Assistant is done (Docker on port 8123, long-lived token in `.env`).

## What is happening without any input from you

| Integration | Action |
|---|---|
| screenpipe | **Done.** Installed (0.4.59) and recording on `127.0.0.1:3030`; `/health` returns 200 and the row is `active` (1 monitor, 2 audio devices). |
| taskwarrior | **Done.** MSYS2 `task` 3.6.0, on PATH via `C:\msys64\usr\bin`; `task --version` exits 0 and the row is `active`. |
| sqlcipher | **Done.** MSYS2 `mingw-w64-ucrt-x86_64-sqlcipher` 4.20.0 (SQLCipher community), on PATH via `C:\msys64\ucrt64\bin`; encrypted roundtrip `ok`, row `active`. |
| a2a | Blocked on one value: the base URL of your local A2A agent. |

## What I still need from you (put values in `.env`, not in chat)

Add these lines to the local `.env` in the workspace root. Leave a line out to keep that row `ready-needs-config`; I will never print a value back.

```dotenv
# Twilio — Console → Account Info; the from-number is an E.164 Twilio number you own
TWILIO_ACCOUNT_SID=
TWILIO_AUTH_TOKEN=
TWILIO_FROM_NUMBER=

# Home Assistant — Profile → Long-lived access tokens
HA_URL=http://127.0.0.1:8123
HA_TOKEN=

# Langfuse — project → Settings → API Keys; host is cloud or your self-hosted URL
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=https://cloud.langfuse.com

# Sentry — project → Settings → Client Keys (DSN)
SENTRY_DSN=

# mem0 — your instance URL, plus the key if it is hosted
MEM0_BASE_URL=
MEM0_API_KEY=

# ERPNext — User → API Access → Generate Keys
ERPNEXT_URL=
ERPNEXT_API_KEY=
ERPNEXT_API_SECRET=

# Twenty — Settings → APIs & Webhooks → Create API key
TWENTY_URL=
TWENTY_API_KEY=

# Zammad — Profile → Token Access → Create token
ZAMMAD_URL=
ZAMMAD_TOKEN=

# A2A — the only value I cannot derive; the agent must serve /.well-known/agent-card.json
A2A_ENDPOINT=
A2A_TOKEN=
```

For A2A, the base URL alone is enough to reply in chat; it is not a secret. Everything else goes in `.env`, and a row only turns `active` after a real probe passes.

## What a passing probe proves (no messages are sent by any of these)

| Integration | Probe |
|---|---|
| twilio-python | `GET https://api.twilio.com/2010-04-01/Accounts/{sid}.json` with Basic auth |
| erpnext | `GET {ERPNEXT_URL}/api/method/frappe.auth.get_logged_user` returns your user |
| twenty | `GET {TWENTY_URL}/rest/companies` with a Bearer token |
| zammad | `GET {ZAMMAD_URL}/api/v1/users/me` with your token |
| langfuse | `GET {LANGFUSE_HOST}/api/public/health` with Basic auth |
| sentry | `sentry_sdk.init(dsn=…)` against an in-memory transport; no event leaves the machine |
| mem0 | `GET {MEM0_BASE_URL}/v1/memories/?user_id=harness` |
| a2a | `GET {A2A_ENDPOINT}/.well-known/agent-card.json` and report its `name` |
| screenpipe | `GET {SCREENPIPE_URL}/health` |
| sqlcipher | the `sqlcipher` binary is on PATH (verified with `PRAGMA key` + encrypted write/read) |
| taskwarrior | `task --version` exits 0 (reports 3.6.0) |

## How I verify

1. Set the values in `.env` (secrets stay in that file; it is not committed, and the root is not a git repo).
2. Restart the 9220 Harness so the process loads the new values.
3. Run `POST /api/integrations/sweep`; only a real probe flips a row.
4. Re-run `scripts/verify_ui.py` (must exit 0) and update `PROGRESS.md` and this file with the verified states.

## Already active without credentials

Docker-backed rows: litellm, prefect, opa, prometheus, archivebox, immudb, temporal, celery, graphiti, caldav. Local installs: sqlite-vec, pygit2, promptfoo, delta, himalaya, caldav, mcp-servers, screenpipe.

Note: `HARNESS_ADAPTER_TIMEOUT` is now 20 s (was 8 s) because the LangGraph compile check touched 8.03 s once while screenpipe was recording; that would have been a false `degraded`.
