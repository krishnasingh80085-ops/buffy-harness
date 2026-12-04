"""Shared fixtures. Every test runs against a temp state dir and a temp workspace."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.core.config import HarnessConfig  # noqa: E402
from harness.core.registry import load_registry  # noqa: E402


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def registry():
    return load_registry(ROOT / "harness" / "registry.yaml")


@pytest.fixture()
def config(tmp_path: Path) -> HarnessConfig:
    cfg = HarnessConfig(
        workspace=tmp_path,
        hermes_home=tmp_path / ".hermes_home",
        state_dir=tmp_path / ".harness_state",
        registry_path=ROOT / "harness" / "registry.yaml",
        hermes_port=19219,
        ui_port=19220,
        gateway_port=19221,
        adapter_timeout_s=0.5,
        health_interval_s=15.0,
        daily_budget_usd=5.0,
        proactive_tick_s=5.0,
    )
    cfg.ensure_dirs()
    return cfg


@pytest.fixture()
def harness(config: HarnessConfig):
    from harness.runtime import Harness

    return Harness(config)
