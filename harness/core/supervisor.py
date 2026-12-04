"""Lazy adapter lifecycle + health supervision.

An adapter that is missing, misconfigured, or broken can never stop the UI:
imports happen on demand, every call is timed out, and failures are recorded as
truthful health states.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import time
from typing import Any

from .adapters import AdapterResult, HealthState, IntegrationAdapter
from .events import EventBus, bus as default_bus
from .registry import RegisteredIntegration, Registry, load_registry


class DisabledAdapter(IntegrationAdapter):
    """Stands in for a registry row whose adapter is not implemented yet."""

    def __init__(self, config: Any, entry: RegisteredIntegration, reason: str) -> None:
        super().__init__(config)
        self.id = entry.id
        self.tier = entry.tier
        self.capability = entry.purpose
        self.requires = tuple(entry.requires)
        self.reason = reason

    async def probe(self) -> AdapterResult:
        return AdapterResult(ok=False, state=HealthState.DISABLED, detail=self.reason)


class AdapterSupervisor:
    def __init__(
        self,
        config: Any = None,
        registry: Registry | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        from .config import get_config

        self.config = config or get_config()
        self.registry = registry or load_registry(self.config.registry_path)
        self.bus = event_bus or default_bus
        self._instances: dict[str, IntegrationAdapter] = {}
        self._health: dict[str, AdapterResult] = {}
        self._states: dict[str, str] = {}
        self._last_sweep: float = 0.0
        self._lock = asyncio.Lock()
        # Self-tests do real work (subprocesses, HTTP round-trips) so they get a
        # wider budget than a health probe, but still a hard ceiling.
        self.timeout_s = float(os.environ.get("HARNESS_SELFTEST_TIMEOUT", "60"))

    # -- lifecycle -----------------------------------------------------
    def get(self, integration_id: str) -> IntegrationAdapter:
        if integration_id in self._instances:
            return self._instances[integration_id]
        entry = self.registry.get(integration_id)
        adapter = self._build(entry)
        self._instances[integration_id] = adapter
        return adapter

    def _build(self, entry: RegisteredIntegration) -> IntegrationAdapter:
        if not entry.implemented:
            reason = entry.notes or "adapter not implemented yet; tracked in PROGRESS.md"
            return DisabledAdapter(self.config, entry, reason)
        try:
            module = importlib.import_module(entry.module)
        except Exception as exc:  # noqa: BLE001
            return DisabledAdapter(
                self.config, entry, f"adapter import failed: {type(exc).__name__}: {exc}"
            )
        cls = getattr(module, entry.class_name, None)
        if cls is None:
            return DisabledAdapter(
                self.config, entry, f"{entry.module} has no class {entry.class_name}"
            )
        try:
            instance = cls(self.config)
        except Exception as exc:  # noqa: BLE001
            return DisabledAdapter(
                self.config, entry, f"adapter init failed: {type(exc).__name__}: {exc}"
            )
        instance.id = entry.id
        instance.tier = entry.tier
        instance.capability = entry.purpose
        instance.requires = tuple(entry.requires)
        return instance

    # -- health --------------------------------------------------------
    async def sweep(self, limit: int | None = None) -> list[dict[str, Any]]:
        async with self._lock:
            entries = list(self.registry.entries)
            if limit:
                entries = entries[:limit]
            results = await asyncio.gather(
                *(self._check(entry) for entry in entries), return_exceptions=True
            )
            self._last_sweep = time.time()
            for entry, result in zip(entries, results, strict=True):
                if isinstance(result, BaseException):
                    self._health[entry.id] = AdapterResult(
                        ok=False,
                        state=HealthState.DEGRADED,
                        detail=f"sweep error: {result}",
                    )
                previous = self._states.get(entry.id)
                current = str(self._health[entry.id].state)
                self._states[entry.id] = current
                if previous is not None and previous != current:
                    self.bus.publish(
                        "integration.state_changed",
                        {"id": entry.id, "from": previous, "to": current,
                         "detail": self._health[entry.id].detail},
                        source="supervisor",
                        severity="warn" if current != "active" else "info",
                    )
            return self.snapshot()

    async def _check(self, entry: RegisteredIntegration) -> AdapterResult:
        adapter = self.get(entry.id)
        result = await adapter.health()
        self._health[entry.id] = result
        return result

    async def self_test(self, integration_id: str) -> dict[str, Any]:
        entry = self.registry.get(integration_id)
        adapter = self.get(integration_id)
        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(adapter.self_test(), timeout=self.timeout_s)
        except asyncio.TimeoutError:
            result = AdapterResult(
                ok=False, state=HealthState.DEGRADED,
                detail=f"self-test timed out after {self.timeout_s:.0f}s",
            )
        except Exception as exc:  # noqa: BLE001 - a broken adapter must not 500 the UI
            result = AdapterResult(
                ok=False, state=HealthState.DEGRADED,
                detail=f"self-test error: {type(exc).__name__}: {exc}",
            )
        result.latency_ms = (time.perf_counter() - started) * 1000
        self._health[entry.id] = result
        self._states[entry.id] = str(result.state)
        self.bus.publish(
            "integration.self_test",
            {"id": entry.id, "state": str(result.state), "detail": result.detail},
            source="supervisor",
            severity="info" if result.ok else "warn",
        )
        return {"id": entry.id, **result.as_dict()}

    async def run(self, integration_id: str, action: str, **kwargs: Any) -> dict[str, Any]:
        adapter = self.get(integration_id)
        result = await adapter.run(action, **kwargs)
        self.bus.publish(
            "integration.action",
            {"id": integration_id, "action": action, "ok": result.ok,
             "state": str(result.state), "detail": result.detail},
            source="supervisor",
            severity="info" if result.ok else "warn",
        )
        return {"id": integration_id, "action": action, **result.as_dict()}

    # -- views ---------------------------------------------------------
    def snapshot(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for entry in self.registry.entries:
            health = self._health.get(entry.id)
            adapter = self._instances.get(entry.id)
            rows.append(
                {
                    **entry.as_dict(),
                    "status": str(health.state) if health else (
                        "disabled" if not entry.implemented
                        else ("ready-needs-config" if entry.requires else "active")
                    ),
                    "detail": health.detail if health else (entry.notes or "not yet probed"),
                    "latency_ms": round(health.latency_ms, 2) if health else None,
                    "checked_at": health.checked_at if health else None,
                    "breaker": adapter.breaker.snapshot() if adapter else None,
                }
            )
        return rows

    def summary(self) -> dict[str, Any]:
        rows = self.snapshot()
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        return {
            "total": len(rows),
            "implemented": sum(1 for row in rows if row["implemented"]),
            "pending": sum(1 for row in rows if not row["implemented"]),
            "states": counts,
            "last_sweep": self._last_sweep,
            "subsystems": self.registry.subsystems(),
        }

    async def health_loop(self, interval: float | None = None) -> None:
        interval = interval or float(getattr(self.config, "health_interval_s", 15.0))
        while True:
            try:
                await self.sweep()
            except Exception as exc:  # noqa: BLE001
                self.bus.publish(
                    "supervisor.sweep_failed", {"error": str(exc)}, severity="error"
                )
            await asyncio.sleep(interval)
