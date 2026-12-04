"""Workspace-scoped configuration. All state stays inside the workspace."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader; never overrides variables already in the environment."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(slots=True)
class HarnessConfig:
    workspace: Path = WORKSPACE_ROOT
    hermes_home: Path = field(default_factory=lambda: WORKSPACE_ROOT / ".hermes_home")
    state_dir: Path = field(default_factory=lambda: WORKSPACE_ROOT / ".harness_state")
    registry_path: Path = field(default_factory=lambda: WORKSPACE_ROOT / "harness" / "registry.yaml")
    hermes_port: int = 9219
    ui_port: int = 9220
    gateway_port: int = 9221
    host: str = "127.0.0.1"
    adapter_timeout_s: float = 8.0
    health_interval_s: float = 15.0
    daily_budget_usd: float = 5.0
    proactive_tick_s: float = 5.0
    # Weight at which the proactive loop acts without asking for approval.
    autonomy_weight: float = 6.0
    # Directories scanned for active git repositories (attention tracking).
    watch_paths: list[Path] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.workspace = Path(self.workspace).resolve()
        self.hermes_home = Path(self.hermes_home).resolve()
        self.state_dir = Path(self.state_dir).resolve()
        self.registry_path = Path(self.registry_path).resolve()
        if not self.watch_paths:
            self.watch_paths = [self.workspace]
        else:
            self.watch_paths = [Path(path).resolve() for path in self.watch_paths]

    @property
    def hermes_url(self) -> str:
        return f"http://{self.host}:{self.hermes_port}"

    @property
    def ui_url(self) -> str:
        return f"http://{self.host}:{self.ui_port}"

    @property
    def gateway_url(self) -> str:
        return f"http://{self.host}:{self.gateway_port}"

    @property
    def kill_switch_file(self) -> Path:
        return self.state_dir / "kill_switch.json"

    @property
    def approvals_file(self) -> Path:
        return self.state_dir / "approvals.json"

    @property
    def audit_file(self) -> Path:
        return self.state_dir / "audit.jsonl"

    @property
    def events_file(self) -> Path:
        """Cross-process event journal shared by the gateway and the UI feed."""
        return self.state_dir / "events.jsonl"

    @property
    def budget_file(self) -> Path:
        return self.state_dir / "budget.json"

    @property
    def sandbox_dir(self) -> Path:
        return self.state_dir / "sandbox"

    def ensure_dirs(self) -> None:
        for path in (self.state_dir, self.sandbox_dir):
            path.mkdir(parents=True, exist_ok=True)


_cached: HarnessConfig | None = None


def get_config(reload: bool = False) -> HarnessConfig:
    global _cached
    if _cached is not None and not reload:
        return _cached
    _load_dotenv(WORKSPACE_ROOT / ".env")

    # The shipped .env template leaves these blank; an empty value must mean
    # "use the default", never "resolve to the current directory".
    def env_path(name: str, default: Path) -> Path:
        raw = os.environ.get(name, "").strip()
        return Path(raw).resolve() if raw else Path(default).resolve()

    workspace = env_path("HARNESS_WORKSPACE", WORKSPACE_ROOT)
    home = env_path("HERMES_HOME", workspace / ".hermes_home")
    cfg = HarnessConfig(
        workspace=workspace,
        hermes_home=home,
        state_dir=env_path("HARNESS_STATE_DIR", workspace / ".harness_state"),
        registry_path=env_path("HARNESS_REGISTRY", workspace / "harness" / "registry.yaml"),
        hermes_port=_env_int("HARNESS_HERMES_PORT", 9219),
        ui_port=_env_int("HARNESS_UI_PORT", 9220),
        gateway_port=_env_int("HARNESS_GATEWAY_PORT", 9221),
        host=os.environ.get("HARNESS_HOST", "").strip() or "127.0.0.1",
        adapter_timeout_s=float(os.environ.get("HARNESS_ADAPTER_TIMEOUT", "8")),
        health_interval_s=float(os.environ.get("HARNESS_HEALTH_INTERVAL", "15")),
        daily_budget_usd=float(os.environ.get("HARNESS_DAILY_BUDGET_USD", "5")),
        proactive_tick_s=float(os.environ.get("HARNESS_PROACTIVE_TICK", "5")),
        autonomy_weight=_env_float("HARNESS_AUTONOMY_WEIGHT", 6.0),
        watch_paths=[
            Path(path)
            for path in os.environ.get("HARNESS_WATCH_PATHS", "").split(os.pathsep)
            if path.strip()
        ],
    )
    cfg.ensure_dirs()
    _cached = cfg
    return cfg
