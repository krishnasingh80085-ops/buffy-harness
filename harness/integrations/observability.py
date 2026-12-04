"""Telemetry, drift detection and evaluation integrations."""

from __future__ import annotations

from typing import Any

from harness.core.adapters import AdapterResult, HealthState, IntegrationAdapter
from harness.integrations import _util as u


class LangfuseAdapter(IntegrationAdapter):
    """Tier 3: Langfuse traces for full-lifecycle telemetry."""

    requires = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"])
        if missing:
            return missing
        host = (u.env("LANGFUSE_HOST") or "https://cloud.langfuse.com").rstrip("/")
        import base64

        token = base64.b64encode(
            f"{u.env('LANGFUSE_PUBLIC_KEY')}:{u.env('LANGFUSE_SECRET_KEY')}".encode()
        ).decode()
        result = await u.http_probe(f"{host}/api/public/health",
                                    headers={"Authorization": f"Basic {token}"},
                                    expect_json=True)
        if result.ok:
            result.detail = "Langfuse reachable"
        return result


class OpenTelemetryAdapter(IntegrationAdapter):
    """Tier 1: OpenTelemetry spans exported by the harness."""

    async def probe(self) -> AdapterResult:
        return u.in_process("opentelemetry.sdk", package="opentelemetry-sdk")

    async def self_test(self) -> AdapterResult:
        try:
            from opentelemetry import trace
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import SimpleSpanProcessor
            from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
                InMemorySpanExporter,
            )

            exporter = InMemorySpanExporter()
            provider = TracerProvider()
            provider.add_span_processor(SimpleSpanProcessor(exporter))
            tracer = provider.get_tracer("harness.selftest")
            with tracer.start_as_current_span("harness.selftest") as span:
                span.set_attribute("harness.phase", "selftest")
            spans = exporter.get_finished_spans()
            trace.set_tracer_provider(provider)
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        if not spans or spans[0].name != "harness.selftest":
            return AdapterResult(False, HealthState.DEGRADED, "span was not exported")
        return AdapterResult(True, HealthState.ACTIVE, "span exported",
                             data={"spans": len(spans)})


class PrometheusAdapter(IntegrationAdapter):
    """Tier 3: Prometheus server queries for DB/telemetry triggers."""

    requires = ("PROMETHEUS_URL",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["PROMETHEUS_URL"])
        if missing:
            return missing
        base = u.env("PROMETHEUS_URL").rstrip("/")
        return await u.http_probe(f"{base}/-/healthy")

    async def action_query(self, query: str = "up", **_: Any) -> AdapterResult:
        base = u.env("PROMETHEUS_URL").rstrip("/")
        headers = {}
        if u.env("PROMETHEUS_TOKEN"):
            headers["Authorization"] = f"Bearer {u.env('PROMETHEUS_TOKEN')}"
        result = await u.http_probe(f"{base}/api/v1/query", headers=headers, method="POST",
                                    json_body={"query": query}, expect_json=True)
        if result.ok and isinstance(result.data, dict):
            series = result.data.get("data", {}).get("result", [])
            result.detail = f"{len(series)} series"
        return result


class EvidentlyAdapter(IntegrationAdapter):
    """Tier 2: Evidently drift reports over harness telemetry."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("evals", "evidently")


class DeepEvalAdapter(IntegrationAdapter):
    """Tier 2: DeepEval regression suites for proactive decisions."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("evals", "deepeval")


class PromptfooAdapter(IntegrationAdapter):
    """Tier 3: promptfoo CLI regression runs."""

    async def probe(self) -> AdapterResult:
        binary = u.binary("promptfoo")
        if binary:
            return AdapterResult(True, HealthState.ACTIVE, f"promptfoo at {binary}")
        return AdapterResult(
            False, HealthState.READY_NEEDS_CONFIG,
            "promptfoo binary not on PATH (npm i -g promptfoo)",
        )


class InspectAIAdapter(IntegrationAdapter):
    """Tier 2: Inspect AI evaluation logs."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("evals", "inspect_ai")
