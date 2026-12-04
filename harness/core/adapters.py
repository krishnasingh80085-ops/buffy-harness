"""The strict adapter contract every integration implements.

No adapter may report success without doing the work it was asked to do. Health is a
measured fact (import works, binary exists, endpoint answers), not an assumption.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class HealthState(StrEnum):
    ACTIVE = "active"
    READY_NEEDS_CONFIG = "ready-needs-config"
    SIDECAR_STOPPED = "sidecar-stopped"
    DEGRADED = "degraded"
    DISABLED = "disabled"


class CircuitOpenError(RuntimeError):
    """Raised when a call is refused because the adapter's breaker is open."""


@dataclass(slots=True)
class AdapterResult:
    ok: bool
    state: HealthState
    detail: str = ""
    data: Any = None
    latency_ms: float = 0.0
    checked_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "state": str(self.state),
            "detail": self.detail,
            "data": self.data,
            "latency_ms": round(self.latency_ms, 2),
            "checked_at": self.checked_at,
        }


class CircuitBreaker:
    """Per-adapter breaker: N failures opens it for `cooldown` seconds."""

    def __init__(self, threshold: int = 3, cooldown: float = 30.0) -> None:
        self.threshold = threshold
        self.cooldown = cooldown
        self.failures = 0
        self.opened_at = 0.0

    @property
    def is_open(self) -> bool:
        if self.opened_at == 0.0:
            return False
        if time.monotonic() - self.opened_at >= self.cooldown:
            self.failures = 0
            self.opened_at = 0.0
            return False
        return True

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = 0.0

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = time.monotonic()

    def check(self) -> None:
        if self.is_open:
            remaining = self.cooldown - (time.monotonic() - self.opened_at)
            raise CircuitOpenError(f"circuit open; retry in {remaining:.1f}s")

    def snapshot(self) -> dict[str, Any]:
        return {
            "open": self.is_open,
            "failures": self.failures,
            "threshold": self.threshold,
            "cooldown_s": self.cooldown,
        }


class IntegrationAdapter(ABC):
    """Base class for all 63 integrations.

    Subclasses set `id`, `tier`, `requires` and implement `probe()` (a cheap, real
    reachability/import check) and `self_test()` (an end-to-end exercise).
    """

    id: str = ""
    tier: int = 1
    requires: tuple[str, ...] = ()
    capability: str = ""

    def __init__(self, config: Any = None) -> None:
        self.config = config
        self.breaker = CircuitBreaker()
        self.last_result: AdapterResult | None = None

    # -- configuration -------------------------------------------------
    def missing_config(self) -> list[str]:
        import os

        return [name for name in self.requires if not os.environ.get(name)]

    async def probe(self) -> AdapterResult:
        """Real reachability check. Default: is the required config present?"""
        missing = self.missing_config()
        if missing:
            return AdapterResult(
                ok=False,
                state=HealthState.READY_NEEDS_CONFIG,
                detail="missing config: " + ", ".join(missing),
            )
        return AdapterResult(ok=True, state=HealthState.ACTIVE, detail="configured")

    async def self_test(self) -> AdapterResult:
        """End-to-end test. Default delegates to probe; override with real work."""
        return await self.probe()

    async def health(self) -> AdapterResult:
        self.breaker.check()
        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(self.probe(), timeout=self._timeout())
            self.breaker.record_success()
        except asyncio.TimeoutError:
            self.breaker.record_failure()
            result = AdapterResult(
                ok=False, state=HealthState.DEGRADED, detail="health probe timed out"
            )
        except Exception as exc:  # noqa: BLE001 - adapters must never crash the UI
            self.breaker.record_failure()
            result = AdapterResult(
                ok=False, state=HealthState.DEGRADED, detail=f"{type(exc).__name__}: {exc}"
            )
        result.latency_ms = (time.perf_counter() - started) * 1000
        self.last_result = result
        return result

    async def run(self, action: str, **kwargs: Any) -> AdapterResult:
        self.breaker.check()
        handler = getattr(self, f"action_{action}", None)
        if handler is None:
            return AdapterResult(
                ok=False,
                state=HealthState.DEGRADED,
                detail=f"unknown action {action!r} for adapter {self.id!r}",
            )
        started = time.perf_counter()
        try:
            result = await asyncio.wait_for(handler(**kwargs), timeout=self._timeout())
            self.breaker.record_success()
        except asyncio.TimeoutError:
            self.breaker.record_failure()
            result = AdapterResult(
                ok=False, state=HealthState.DEGRADED, detail=f"action {action} timed out"
            )
        except Exception as exc:  # noqa: BLE001
            self.breaker.record_failure()
            result = AdapterResult(
                ok=False,
                state=HealthState.DEGRADED,
                detail=f"{type(exc).__name__}: {exc}",
            )
        result.latency_ms = (time.perf_counter() - started) * 1000
        return result

    def _timeout(self) -> float:
        cfg = self.config
        return float(getattr(cfg, "adapter_timeout_s", 8.0))

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tier": self.tier,
            "requires": list(self.requires),
            "capability": self.capability,
            "breaker": self.breaker.snapshot(),
            "last": self.last_result.as_dict() if self.last_result else None,
        }
