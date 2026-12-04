"""Model routing, DAG/queue orchestration and retry primitives."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import urlparse

from harness.core.adapters import AdapterResult, HealthState, IntegrationAdapter
from harness.integrations import _util as u


class LiteLLMAdapter(IntegrationAdapter):
    """Tier 3: LiteLLM proxy; the source of truth for spend and model routing."""

    requires = ("LITELLM_BASE_URL",)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if u.env("LITELLM_API_KEY"):
            headers["Authorization"] = f"Bearer {u.env('LITELLM_API_KEY')}"
        return headers

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["LITELLM_BASE_URL"])
        if missing:
            return missing
        base = u.env("LITELLM_BASE_URL").rstrip("/")
        result = await u.http_probe(f"{base}/v1/models", headers=self._headers(),
                                    expect_json=True)
        if result.ok:
            models = result.data.get("data", []) if isinstance(result.data, dict) else []
            result.detail = f"LiteLLM reachable, {len(models)} model(s)"
        return result

    async def action_spend(self, **_: Any) -> AdapterResult:
        base = u.env("LITELLM_BASE_URL").rstrip("/")
        result = await u.http_probe(f"{base}/spend/logs", headers=self._headers(),
                                    expect_json=True)
        if result.ok:
            result.detail = "spend logs retrieved"
        return result


class RouteLLMAdapter(IntegrationAdapter):
    """Tier 2: RouteLLM difficulty classifier for model routing."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("orchestration", "routellm")


class PrefectAdapter(IntegrationAdapter):
    """Tier 3: Prefect API for durable DAG orchestration."""

    requires = ("PREFECT_API_URL",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["PREFECT_API_URL"])
        if missing:
            return missing
        base = u.env("PREFECT_API_URL").rstrip("/")
        headers = {}
        if u.env("PREFECT_API_KEY"):
            headers["Authorization"] = f"Bearer {u.env('PREFECT_API_KEY')}"
        return await u.http_probe(f"{base}/health", headers=headers, expect_json=True)


class TemporalAdapter(IntegrationAdapter):
    """Tier 3: Temporal frontend gRPC port for steerable workflows."""

    requires = ("TEMPORAL_ADDRESS",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["TEMPORAL_ADDRESS"])
        if missing:
            return missing
        address = u.env("TEMPORAL_ADDRESS")
        host, _, port = address.rpartition(":")
        if not host:
            host, port = address, "7233"
        return u.tcp_probe(host, int(port) if port.isdigit() else 7233)


class CeleryAdapter(IntegrationAdapter):
    """Tier 3: Celery workers over a broker, used for reprioritisation."""

    requires = ("CELERY_BROKER_URL",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["CELERY_BROKER_URL"])
        if missing:
            return missing
        parsed = urlparse(u.env("CELERY_BROKER_URL"))
        if parsed.scheme in ("redis", "rediss") and parsed.hostname:
            result = u.tcp_probe(parsed.hostname, parsed.port or 6379)
            if result.ok:
                result.detail = "broker reachable"
            return result
        return await u.sidecar_probe("orchestration", "celery")


class APSchedulerAdapter(IntegrationAdapter):
    """Tier 1: self-set timers that feed the proactive loop."""

    async def probe(self) -> AdapterResult:
        return u.in_process("apscheduler", package="APScheduler")

    async def self_test(self) -> AdapterResult:
        from datetime import datetime, timedelta

        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        fired: list[float] = []
        scheduler = AsyncIOScheduler(event_loop=asyncio.get_running_loop())
        # misfire_grace_time=None: the probe must not be skipped just because a busy event
        # loop delayed it past APScheduler's default 1s grace window.
        scheduler.add_job(lambda: fired.append(time.time()), "date",
                          run_date=datetime.now() + timedelta(seconds=0.05),
                          misfire_grace_time=None)
        scheduler.start()
        try:
            await asyncio.sleep(0.3)
        finally:
            scheduler.shutdown(wait=False)
        return AdapterResult(
            bool(fired), HealthState.ACTIVE if fired else HealthState.DEGRADED,
            "timer fired" if fired else "timer did not fire",
        )

    async def action_schedule(self, seconds: float = 60.0, label: str = "proactive-timer",
                              **_: Any) -> AdapterResult:
        from datetime import datetime, timedelta

        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        scheduler = AsyncIOScheduler(event_loop=asyncio.get_running_loop())
        due = datetime.now() + timedelta(seconds=float(seconds))
        scheduler.add_job(
            lambda: self._emit_timer(label), "date", run_date=due, id=f"{label}-{time.time()}"
        )
        scheduler.start()
        await asyncio.sleep(0.01)
        scheduler.shutdown(wait=False)
        return AdapterResult(True, HealthState.ACTIVE, f"timer {label!r} scheduled for {due}",
                             data={"due": due.isoformat()})

    def _emit_timer(self, label: str) -> None:
        from harness.core.events import bus

        bus.publish("proactive.timer_fired", {"label": label}, source="apscheduler",
                    severity="action")


class AnyIOAdapter(IntegrationAdapter):
    """Tier 1: structured parallel fan-out with cancellation."""

    async def probe(self) -> AdapterResult:
        return u.in_process("anyio", package="anyio")

    async def self_test(self) -> AdapterResult:
        import anyio

        results: list[int] = []

        async def worker(value: int) -> None:
            await anyio.sleep(0)
            results.append(value * 2)

        async with anyio.create_task_group() as group:
            for value in (1, 2, 3):
                group.start_soon(worker, value)
        ok = sorted(results) == [2, 4, 6]
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             f"fan-out results {sorted(results)}")

    async def action_fanout(self, count: int = 4, **_: Any) -> AdapterResult:
        import anyio

        seen: list[int] = []

        async def worker(index: int) -> None:
            await anyio.sleep(0.01)
            seen.append(index)

        started = time.perf_counter()
        async with anyio.create_task_group() as group:
            for index in range(max(1, min(int(count), 64))):
                group.start_soon(worker, index)
        elapsed = (time.perf_counter() - started) * 1000
        return AdapterResult(True, HealthState.ACTIVE, f"{len(seen)} tasks fanned out",
                             data={"count": len(seen), "elapsed_ms": round(elapsed, 2)})


class TenacityAdapter(IntegrationAdapter):
    """Tier 1: retry/backoff for the self-correction loop."""

    async def probe(self) -> AdapterResult:
        return u.in_process("tenacity", package="tenacity")

    async def self_test(self) -> AdapterResult:
        from tenacity import retry, stop_after_attempt, wait_fixed

        attempts = {"n": 0}

        @retry(stop=stop_after_attempt(3), wait=wait_fixed(0), reraise=True)
        def flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise RuntimeError("transient")
            return "ok"

        value = flaky()
        ok = value == "ok" and attempts["n"] == 3
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             f"succeeded after {attempts['n']} attempts")

    async def action_retry(self, failures: int = 2, **_: Any) -> AdapterResult:
        from tenacity import retry, stop_after_attempt, wait_fixed

        counter = {"n": 0}
        target = max(0, min(int(failures), 5))

        @retry(stop=stop_after_attempt(target + 1), wait=wait_fixed(0), reraise=True)
        def task() -> int:
            counter["n"] += 1
            if counter["n"] <= target:
                raise RuntimeError("injected failure")
            return counter["n"]

        try:
            final = task()
        except RuntimeError as exc:
            return AdapterResult(False, HealthState.DEGRADED, f"retries exhausted: {exc}")
        return AdapterResult(True, HealthState.ACTIVE, f"recovered on attempt {final}",
                             data={"attempts": final})
