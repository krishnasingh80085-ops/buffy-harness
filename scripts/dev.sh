#!/usr/bin/env bash
# Launch the supervised workspace stack:
#   127.0.0.1:9219  native Hermes dashboard
#   127.0.0.1:9220  Harness unified UI
#   127.0.0.1:9221  webhook / A2A / MCP gateway
#   127.0.0.1:9999  local A2A echo agent (agent card + JSON-RPC)
#   127.0.0.1:3030  screenpipe recorder (needs npx; health at /health)
#
# Lifecycle: screenpipe is a child of this shell. It stops when this shell exits (Ctrl+C or
# closing the terminal), together with the rest of the stack. It is not detached.
#
# The system-wide Hermes install (~/.hermes, %LOCALAPPDATA%\hermes, port 9119) is never
# touched: HERMES_HOME is forced inside this workspace and only the workspace venv is used.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export HERMES_HOME="$ROOT/.hermes_home"
if command -v cygpath >/dev/null 2>&1; then
  ROOT_NATIVE="$(cygpath -w "$ROOT")"
else
  ROOT_NATIVE="$ROOT"
fi
export HARNESS_WORKSPACE="$ROOT_NATIVE"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
export HARNESS_HERMES_PORT="${HARNESS_HERMES_PORT:-9219}"
export HARNESS_UI_PORT="${HARNESS_UI_PORT:-9220}"
export HARNESS_GATEWAY_PORT="${HARNESS_GATEWAY_PORT:-9221}"

if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/.env"
  set +a
fi

# MSYS2-provided CLI integrations (task in usr/bin, sqlcipher in ucrt64/bin). Appended, never
# prepended, so MSYS2 coreutils cannot shadow the Windows tools.
MSYS2_ROOT="${MSYS2_ROOT:-/c/msys64}"
if [ -d "$MSYS2_ROOT" ]; then
  export PATH="$PATH:$MSYS2_ROOT/usr/bin:$MSYS2_ROOT/ucrt64/bin"
fi

VENV="$ROOT/.venvs/core"
if [ -x "$VENV/Scripts/python.exe" ]; then
  PY="$VENV/Scripts/python.exe"
  HERMES="$VENV/Scripts/hermes.exe"
else
  PY="$VENV/bin/python"
  HERMES="$VENV/bin/hermes"
fi
if [ ! -x "$PY" ]; then
  echo "error: missing $PY - run scripts/bootstrap.sh first" >&2
  exit 1
fi
if [ ! -x "$HERMES" ]; then
  echo "error: missing $HERMES - run scripts/bootstrap.sh first" >&2
  exit 1
fi

LOG_DIR="$ROOT/.harness_state/logs"
mkdir -p "$LOG_DIR"

# --- isolation guard -------------------------------------------------------
if [ "$(cd "$HERMES_HOME" && pwd -P)" != "$(cd "$ROOT" && pwd -P)/.hermes_home" ]; then
  echo "error: HERMES_HOME resolved outside the workspace ($HERMES_HOME)" >&2
  exit 1
fi

is_up() { curl -fsS -m 2 "$1" >/dev/null 2>&1; }

start_service() {
  local name="$1" port="$2" url="$3" logfile="$4"
  shift 4
  if is_up "$url"; then
    echo "  $name already running on :$port (reusing)"
    return 0
  fi
  if "$PY" - "$port" <<'PY'
import socket, sys
port = int(sys.argv[1])
s = socket.socket()
s.settimeout(0.5)
sys.exit(0 if s.connect_ex(("127.0.0.1", port)) != 0 else 1)
PY
  then
    :
  else
    echo "error: port $port is held by another process; refusing to start $name" >&2
    return 1
  fi
  "$@" >"$logfile" 2>&1 &
  local pid=$!
  PIDS+=("$pid")
  echo "  $name -> :$port (pid $pid, log $logfile)"
}

PIDS=()
cleanup() {
  local code=$?
  if [ "${#PIDS[@]}" -gt 0 ]; then
    echo
    echo "shutting down ${#PIDS[@]} harness process(es)..."
    for pid in "${PIDS[@]}"; do
      kill "$pid" 2>/dev/null || true
    done
    for pid in "${PIDS[@]}"; do
      wait "$pid" 2>/dev/null || true
    done
  fi
  exit "$code"
}
trap cleanup INT TERM

echo "workspace: $ROOT"
echo "HERMES_HOME: $HERMES_HOME"
echo "python: $PY"

start_service "hermes-dashboard" "$HARNESS_HERMES_PORT" \
  "http://127.0.0.1:$HARNESS_HERMES_PORT/" "$LOG_DIR/hermes-dashboard.log" \
  "$HERMES" dashboard --host 127.0.0.1 --port "$HARNESS_HERMES_PORT" --no-open

start_service "gateway" "$HARNESS_GATEWAY_PORT" \
  "http://127.0.0.1:$HARNESS_GATEWAY_PORT/health" "$LOG_DIR/gateway.log" \
  "$PY" -m harness.gateway --host 127.0.0.1 --port "$HARNESS_GATEWAY_PORT"

start_service "harness-ui" "$HARNESS_UI_PORT" \
  "http://127.0.0.1:$HARNESS_UI_PORT/api/health" "$LOG_DIR/harness-ui.log" \
  "$PY" -m harness.ui.server --host 127.0.0.1 --port "$HARNESS_UI_PORT"

# Keeps the `a2a` integration active across restarts: the adapter needs the card.
start_service "a2a-agent" "9999" \
  "http://127.0.0.1:9999/.well-known/agent-card.json" "$LOG_DIR/a2a-agent.log" \
  "$PY" "$ROOT/scripts/a2a_echo_agent.py" --port 9999

# Keeps the `screenpipe` integration active across restarts: its row needs /health.
SCREENPIPE_UP=0
if command -v npx >/dev/null 2>&1; then
  SCREENPIPE_UP=1
  start_service "screenpipe" "3030" "http://127.0.0.1:3030/health" "$LOG_DIR/screenpipe.log" \
    npx -y screenpipe@latest record
else
  echo "  screenpipe skipped (npx not on PATH)"
fi

echo
echo "waiting for readiness (up to ${HARNESS_READY_TIMEOUT:-240}s; cold Windows imports of the UI and gateway take ~70s)..."
deadline=$(( $(date +%s) + ${HARNESS_READY_TIMEOUT:-240} ))
while :; do
  if is_up "http://127.0.0.1:$HARNESS_HERMES_PORT/" \
     && is_up "http://127.0.0.1:$HARNESS_UI_PORT/api/health" \
     && is_up "http://127.0.0.1:$HARNESS_GATEWAY_PORT/health" \
     && is_up "http://127.0.0.1:9999/.well-known/agent-card.json" \
     && { [ "$SCREENPIPE_UP" = 0 ] || is_up "http://127.0.0.1:3030/health"; }; then
    break
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "error: stack did not become healthy in ${HARNESS_READY_TIMEOUT:-240}s; check $LOG_DIR/*.log" >&2
    tail -n 20 "$LOG_DIR/hermes-dashboard.log" "$LOG_DIR/harness-ui.log" "$LOG_DIR/gateway.log" "$LOG_DIR/a2a-agent.log" 2>/dev/null || true
    cleanup
  fi
  sleep 1
done

echo
echo "Hermes dashboard : http://127.0.0.1:$HARNESS_HERMES_PORT"
echo "Harness UI       : http://127.0.0.1:$HARNESS_UI_PORT"
echo "Gateway          : http://127.0.0.1:$HARNESS_GATEWAY_PORT"
echo "A2A agent        : http://127.0.0.1:9999"
echo "TUI approvals    : $PY -m harness.ui.tui --help"
echo

if [ "${HARNESS_VERIFY:-0}" = "1" ]; then
  "$PY" "$ROOT/scripts/verify_ui.py"
fi

if [ "${#PIDS[@]}" -eq 0 ]; then
  echo "nothing was started (all surfaces were already up)."
  exit 0
fi

echo "press Ctrl+C to stop the processes started by this script."
wait
