"""The adapter contract: honest health states, injected metadata, circuit breaking."""

from __future__ import annotations

import asyncio

import pytest

from harness.core.adapters import (
    AdapterResult,
    CircuitBreaker,
    CircuitOpenError,
    HealthState,
    IntegrationAdapter,
)
from harness.core.supervisor import AdapterSupervisor, DisabledAdapter

HEALTH_STATES = {s.value for s in HealthState}


def test_supervisor_builds_every_registered_adapter(config, registry):
    supervisor = AdapterSupervisor(config, registry=registry)
    failures: list[str] = []
    for entry in registry:
        adapter = supervisor.get(entry.id)
        if isinstance(adapter, DisabledAdapter):
            failures.append(f"{entry.id}: {adapter.reason}")
            continue
        if adapter.id != entry.id or adapter.tier != entry.tier:
            failures.append(f"{entry.id}: metadata not injected")
        if list(adapter.requires) != list(entry.requires):
            failures.append(f"{entry.id}: requires mismatch")
    assert failures == []


def test_instances_are_cached_per_id(config, registry):
    supervisor = AdapterSupervisor(config, registry=registry)
    first = supervisor.get("fastapi")
    assert supervisor.get("fastapi") is first


@pytest.mark.parametrize("integration_id", ["fastapi", "icalendar", "sqlglot", "trafilatura"])
def test_probe_returns_a_truthful_state(config, registry, integration_id):
    supervisor = AdapterSupervisor(config, registry=registry)
    result = asyncio.run(supervisor.get(integration_id).health())
    assert isinstance(result, AdapterResult)
    assert result.state.value in HEALTH_STATES
    assert result.detail, f"{integration_id} returned no detail"
    if not result.ok:
        assert result.state != HealthState.ACTIVE


def test_summary_counts_every_row(config, registry):
    supervisor = AdapterSupervisor(config, registry=registry)
    summary = supervisor.summary()
    assert summary["total"] == len(registry)
    assert sum(summary["states"].values()) == len(registry)
    assert set(summary["states"]) <= HEALTH_STATES


def test_configured_adapter_reports_missing_config_honestly(config, registry):
    supervisor = AdapterSupervisor(config, registry=registry)
    entry = registry.get("mem0")
    adapter = supervisor.get(entry.id)
    assert adapter.missing_config() == list(entry.requires)


def test_unknown_integration_raises_keyerror(config, registry):
    supervisor = AdapterSupervisor(config, registry=registry)
    with pytest.raises(KeyError):
        supervisor.get("does-not-exist")


def test_circuit_breaker_opens_after_threshold_and_cools_down():
    breaker = CircuitBreaker(threshold=2, cooldown=0.05)
    breaker.check()
    breaker.record_failure()
    breaker.check()
    breaker.record_failure()
    assert breaker.is_open is True
    with pytest.raises(CircuitOpenError):
        breaker.check()
    import time

    time.sleep(0.06)
    assert breaker.is_open is False
    breaker.check()
    breaker.record_success()
    assert breaker.snapshot()["failures"] == 0


def test_adapter_timeout_is_enforced(config):
    class Slow(IntegrationAdapter):
        async def probe(self):
            await asyncio.sleep(2)
            return AdapterResult(ok=True, state=HealthState.ACTIVE, detail="late")

    config.adapter_timeout_s = 0.1
    result = asyncio.run(Slow(config).health())
    assert result.ok is False
    assert result.state in (HealthState.DEGRADED, HealthState.SIDECAR_STOPPED)
    assert "timed out" in result.detail.lower()
