#!/usr/bin/env bash
# One-command bootstrap for the workspace Proactive Harness.
#
# Creates an isolated copy of NousResearch/hermes-agent and everything it needs inside this
# workspace: HERMES_HOME, the core venv (Hermes + harness adapters), optional sidecar venvs, the
# workspace skills, and the harness MCP registration. The system-wide Hermes install
# (~/.hermes, %LOCALAPPDATA%\hermes, port 9119) is never read or modified.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

UPSTREAM_URL="${HERMES_UPSTREAM_URL:-https://github.com/NousResearch/hermes-agent.git}"
UPSTREAM_REF="${HERMES_UPSTREAM_REF:-72568e58}"
HERMES_SRC="$ROOT/hermes-agent"
export HERMES_HOME="$ROOT/.hermes_home"
export HARNESS_WORKSPACE="$ROOT"

SKIP_CLONE=0
SKIP_DEPS=0
WITH_HEAVY=0
VERIFY=0
for arg in "$@"; do
  case "$arg" in
    --skip-clone) SKIP_CLONE=1 ;;
    --skip-deps) SKIP_DEPS=1 ;;
    --with-heavy) WITH_HEAVY=1 ;;
    --verify) VERIFY=1 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

step() { printf '\n== %s\n' "$*"; }

step "checking python"
PYTHON_BIN="${PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
  for candidate in python3.14 python3.13 python3.12 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then PYTHON_BIN="$candidate"; break; fi
  done
fi
if [ -z "$PYTHON_BIN" ]; then
  echo "error: no python interpreter found on PATH" >&2
  exit 1
fi
"$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' \
  || { echo "error: python >= 3.11 is required" >&2; exit 1; }
echo "  $("$PYTHON_BIN" -V 2>&1) at $(command -v "$PYTHON_BIN")"

step "checking isolation"
if [ -e "$HOME/.hermes" ] && [ "$(cd "$HOME/.hermes" && pwd -P)" = "$(cd "$ROOT" && pwd -P)/.hermes_home" ]; then
  echo "error: workspace resolves onto the system ~/.hermes; choose another location" >&2
  exit 1
fi
echo "  HERMES_HOME=$HERMES_HOME"

step "upstream hermes-agent"
if [ ! -d "$HERMES_SRC/.git" ]; then
  if [ "$SKIP_CLONE" = "1" ]; then
    echo "error: $HERMES_SRC is missing and --skip-clone was given" >&2
    exit 1
  fi
  git clone --quiet "$UPSTREAM_URL" "$HERMES_SRC"
fi
if [ -n "$UPSTREAM_REF" ] && git -C "$HERMES_SRC" rev-parse --verify --quiet "$UPSTREAM_REF^{commit}" >/dev/null; then
  if [ "$(git -C "$HERMES_SRC" rev-parse --short HEAD)" != "$(git -C "$HERMES_SRC" rev-parse --short "$UPSTREAM_REF")" ]; then
    git -C "$HERMES_SRC" checkout --quiet "$UPSTREAM_REF"
  fi
fi
echo "  $(git -C "$HERMES_SRC" rev-parse --short HEAD) $(git -C "$HERMES_SRC" describe --tags --always 2>/dev/null || true)"
if [ -n "$(git -C "$HERMES_SRC" status --short)" ]; then
  echo "warning: upstream worktree is dirty; harness code belongs in ./harness" >&2
fi

step "virtual environments"
mkdir -p "$ROOT/.venvs"

# The orchestration sidecar must be built on Python 3.13: NumPy has no Windows wheel for 3.14
# and crewai fails there. Find a 3.13 interpreter via python3.13, the py launcher, or uv.
find_python313() {
  local p=""
  if command -v python3.13 >/dev/null 2>&1; then command -v python3.13; return 0; fi
  if command -v py >/dev/null 2>&1; then
    p="$(py -3.13 -c 'import sys; print(sys.executable)' 2>/dev/null | tr -d '\r' || true)"
    if [ -n "$p" ]; then echo "$p"; return 0; fi
  fi
  if command -v uv >/dev/null 2>&1; then
    p="$(uv python find 3.13 2>/dev/null | tr -d '\r' || true)"
    if [ -n "$p" ]; then echo "$p"; return 0; fi
  fi
  return 1
}

ORCH_PYTHON="${ORCH_PYTHON:-}"
if [ -z "$ORCH_PYTHON" ]; then
  ORCH_PYTHON="$(find_python313 || true)"
fi
if [ -z "$ORCH_PYTHON" ]; then
  echo "error: Python 3.13 is required for the orchestration venv; install it (e.g. uv python install 3.13) or set ORCH_PYTHON" >&2
  exit 1
fi
echo "  orchestration Python: $("$ORCH_PYTHON" -V 2>&1) at $ORCH_PYTHON"

for name in core ml-perception orchestration evals; do
  if [ ! -d "$ROOT/.venvs/$name" ]; then
    if [ "$name" = "orchestration" ]; then
      "$ORCH_PYTHON" -m venv "$ROOT/.venvs/$name"
    else
      "$PYTHON_BIN" -m venv "$ROOT/.venvs/$name"
    fi
    echo "  created .venvs/$name"
  else
    echo "  .venvs/$name exists"
  fi
done

if [ -f "$ROOT/.venvs/orchestration/pyvenv.cfg" ]; then
  # `uv venv` writes version_info = 3.13; `python -m venv` writes version = 3.13.15.
  orch_ver="$(sed -n -e 's/^version_info *= *\([0-9]*\.[0-9]*\).*/\1/p' -e 's/^version *= *\([0-9]*\.[0-9]*\).*/\1/p' "$ROOT/.venvs/orchestration/pyvenv.cfg" | head -n 1)"
  if [ "$orch_ver" != "3.13" ]; then
    echo "warning: .venvs/orchestration is Python ${orch_ver:-unknown}, not 3.13; delete it and rerun bootstrap to rebuild" >&2
  fi
fi

if [ -x "$ROOT/.venvs/core/Scripts/python.exe" ]; then
  PY="$ROOT/.venvs/core/Scripts/python.exe"
  HERMES="$ROOT/.venvs/core/Scripts/hermes.exe"
else
  PY="$ROOT/.venvs/core/bin/python"
  HERMES="$ROOT/.venvs/core/bin/hermes"
fi

if [ "$SKIP_DEPS" = "0" ]; then
  step "core dependencies (Hermes + harness adapters)"
  "$PY" -m pip install --quiet --upgrade pip wheel >/dev/null
  # hermes-agent pins Pillow==13.0.0 (3.14+) while browser-harness pins pillow==12.3.0;
  # that conflict is resolved only through the [tool.uv] overrides in its pyproject, so
  # plain pip cannot install it on Python 3.14. Use uv with the Pillow override.
  HERMES_OVERRIDE="${TMPDIR:-/tmp}/hermes-pillow-override.txt"
  printf 'Pillow==13.0.0\n' > "$HERMES_OVERRIDE"
  if command -v uv >/dev/null 2>&1; then
    # uv is a native Windows binary: on Git Bash it cannot resolve MSYS paths
    # (/tmp/buffy-verify becomes C:\tmp\buffy-verify), so hand it Windows paths.
    uv_src="$HERMES_SRC"
    uv_py="$PY"
    if command -v cygpath >/dev/null 2>&1; then
      uv_src="$(cygpath -w "$HERMES_SRC")"
      uv_py="$(cygpath -w "$PY")"
    fi
    uv pip install --quiet --python "$uv_py" -e "$uv_src[web]" --override "$HERMES_OVERRIDE"
  else
    "$PY" -m pip install --quiet -e "$HERMES_SRC[web]"
  fi
  "$PY" -m pip install --quiet \
    fastapi uvicorn httpx websockets pyyaml python-dotenv tenacity apscheduler sqlglot dateparser \
    icalendar GitPython apprise textual prometheus-client casbin trafilatura pyperclip \
    mss a2a-sdk opentelemetry-api opentelemetry-sdk sentry-sdk "mcp==2.3.0" pytest pytest-asyncio
  echo "  installed into .venvs/core"

  if [ "$WITH_HEAVY" = "1" ]; then
    step "sidecar dependencies (ml-perception, orchestration, evals)"
    for name in ml-perception orchestration evals; do
      sidecar="$ROOT/.venvs/$name/bin/python"
      [ -x "$ROOT/.venvs/$name/Scripts/python.exe" ] && sidecar="$ROOT/.venvs/$name/Scripts/python.exe"
      "$sidecar" -m pip install --quiet --upgrade pip wheel >/dev/null
      case "$name" in
        ml-perception) "$sidecar" -m pip install --quiet pillow pytesseract opencv-python-headless sqlite-vec ;;
        orchestration) "$sidecar" -m pip install --quiet prefect celery redis ;;
        evals) "$sidecar" -m pip install --quiet "pandas<3" deepeval evidently ragas ;;
      esac
      echo "  installed into .venvs/$name"
    done
  else
    echo "  sidecar venvs left empty (adapters report ready-needs-config; rerun with --with-heavy)"
  fi
else
  echo "  --skip-deps: not installing python packages"
fi

step "workspace HERMES_HOME"
mkdir -p "$HERMES_HOME"
if [ ! -f "$HERMES_HOME/config.yaml" ]; then
  "$HERMES" doctor >/dev/null 2>&1 || true
fi
if [ ! -f "$HERMES_HOME/config.yaml" ]; then
  printf 'plugins:\n  enabled: []\n  disabled: []\n' > "$HERMES_HOME/config.yaml"
  echo "  wrote a minimal config.yaml"
fi
echo "  $HERMES_HOME"

step "workspace skills"
mkdir -p "$HERMES_HOME/skills/harness"
for skill_dir in "$ROOT"/harness/skills/*/; do
  [ -f "$skill_dir/SKILL.md" ] || continue
  name="$(basename "$skill_dir")"
  mkdir -p "$HERMES_HOME/skills/harness/$name"
  cp "$skill_dir/SKILL.md" "$HERMES_HOME/skills/harness/$name/SKILL.md"
  echo "  installed skill $name"
done

step 'hermes runtime venv (MCP SDK used by hermes mcp test)'
shopt -s nullglob
if [ -z "$(ls -d "$HERMES_HOME"/installs/*/environments/*/venv 2>/dev/null)" ]; then
  echo "  no staged runtime yet; running hermes doctor to stage it"
  "$HERMES" doctor >/dev/null 2>&1 || true
fi
for venv in "$HERMES_HOME"/installs/*/environments/*/venv; do
  runtime_py="$venv/bin/python"
  [ -x "$venv/Scripts/python.exe" ] && runtime_py="$venv/Scripts/python.exe"
  [ -x "$runtime_py" ] || continue
  if "$runtime_py" -c 'import importlib.util,sys; sys.exit(0 if importlib.util.find_spec("mcp") else 1)'; then
    echo "  $(basename "$(dirname "$(dirname "$(dirname "$venv")")")"): mcp already present"
  else
    echo "  installing mcp==2.3.0 into $venv"
    if command -v uv >/dev/null 2>&1; then
      uv pip install --quiet --python "$runtime_py" "mcp==2.3.0"
    else
      "$runtime_py" -m pip install --quiet "mcp==2.3.0"
    fi
  fi
done
shopt -u nullglob

step "registering harness MCP server"
"$PY" "$ROOT/scripts/register_mcp.py" --workspace "$ROOT"

if [ "$VERIFY" = "1" ]; then
  step "verification gates"
  "$PY" "$ROOT/scripts/verify_registry.py"
  "$PY" "$ROOT/scripts/verify_ui.py" || true
fi

cat <<EOF

bootstrap complete.
  next: ./scripts/dev.sh          # 9219 dashboard, 9220 harness UI, 9221 gateway
  gates: ./.venvs/core/Scripts/python scripts/verify_ui.py
         ./.venvs/core/Scripts/python scripts/verify_registry.py --self-test
EOF
