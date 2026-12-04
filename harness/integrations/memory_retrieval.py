"""Memory, retrieval, ingestion and archiving integrations."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from harness.core.adapters import AdapterResult, HealthState, IntegrationAdapter
from harness.integrations import _util as u


class Mem0Adapter(IntegrationAdapter):
    """Tier 3: mem0 memory API (self-hosted or cloud)."""

    requires = ("MEM0_BASE_URL",)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if u.env("MEM0_API_KEY"):
            headers["Authorization"] = f"Token {u.env('MEM0_API_KEY')}"
        return headers

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["MEM0_BASE_URL"])
        if missing:
            return missing
        base = u.env("MEM0_BASE_URL").rstrip("/")
        result = await u.http_probe(
            f"{base}/v1/memories/?user_id=harness&page=1&page_size=1",
            headers=self._headers(),
            expect_json=True,
        )
        if result.ok:
            result.detail = "mem0 memory API reachable"
        return result

    async def action_add(self, text: str = "", user_id: str = "harness", **_: Any) -> AdapterResult:
        if not text:
            return AdapterResult(False, HealthState.DEGRADED, "text is required")
        base = u.env("MEM0_BASE_URL").rstrip("/")
        body = {"messages": [{"role": "user", "content": text}], "user_id": user_id}
        return await u.http_probe(
            f"{base}/v1/memories/", headers=self._headers(), method="POST",
            json_body=body, expect_json=True,
        )


class GraphitiAdapter(IntegrationAdapter):
    """Tier 3: Graphiti temporal knowledge graph over Neo4j/FalkorDB."""

    requires = ("NEO4J_URI",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["NEO4J_URI"])
        if missing:
            return missing
        parsed = urlparse(u.env("NEO4J_URI"))
        if not parsed.hostname:
            return AdapterResult(False, HealthState.READY_NEEDS_CONFIG, "NEO4J_URI is not a URI")
        return u.tcp_probe(parsed.hostname, parsed.port or 7687)


class HaystackAdapter(IntegrationAdapter):
    """Tier 2: Haystack hybrid retrieval + rerank pipelines."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "haystack")


class SqliteVecAdapter(IntegrationAdapter):
    """Tier 1: sqlite-vec embedding index, used as the offline vector fallback."""

    async def probe(self) -> AdapterResult:
        return u.in_process("sqlite_vec", package="sqlite-vec")

    async def self_test(self) -> AdapterResult:
        import importlib.util

        if importlib.util.find_spec("sqlite_vec") is None:
            return AdapterResult(
                False, HealthState.READY_NEEDS_CONFIG,
                "sqlite_vec not installed in the core venv (pip install sqlite-vec)",
            )
        code = (
            "import json, sqlite3\n"
            "import sqlite_vec\n"
            "db = sqlite3.connect(':memory:')\n"
            "db.enable_load_extension(True)\n"
            "sqlite_vec.load(db)\n"
            "db.execute('create virtual table v using vec0(embedding float[3])')\n"
            "db.execute('insert into v(rowid, embedding) values (1, ?)', (b'\\x00\\x00\\x80?\\x00\\x00\\x00@\\x00\\x00@@',))\n"
            "rows = db.execute('select rowid, distance from v where embedding match ? order by distance limit 1',\n"
            "                   (b'\\x00\\x00\\x80?\\x00\\x00\\x00@\\x00\\x00@@',)).fetchall()\n"
            "print(json.dumps({'rows': rows}))\n"
        )
        import subprocess
        import sys

        try:
            completed = subprocess.run([sys.executable, "-c", code], capture_output=True,
                                       text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        if completed.returncode != 0:
            error = (completed.stderr or completed.stdout).strip()[:300]
            state = (
                HealthState.READY_NEEDS_CONFIG
                if "ModuleNotFoundError" in error or "No module named" in error
                else HealthState.DEGRADED
            )
            return AdapterResult(False, state, error)
        try:
            data = json.loads(completed.stdout.strip())
        except json.JSONDecodeError:
            data = {}
        return AdapterResult(True, HealthState.ACTIVE, "vec0 index queried", data=data)


class SqlcipherAdapter(IntegrationAdapter):
    """Tier 3: SQLCipher CLI for encrypted profile/tenant databases."""

    async def probe(self) -> AdapterResult:
        path = u.binary("sqlcipher")
        if not path:
            return AdapterResult(
                False, HealthState.READY_NEEDS_CONFIG,
                "sqlcipher binary not on PATH (install SQLCipher or use the CLI adapter)",
            )
        return AdapterResult(True, HealthState.ACTIVE, f"sqlcipher at {path}")


class DoclingAdapter(IntegrationAdapter):
    """Tier 2: Docling OCR/layout ingestion for PDFs and scans."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "docling")


class Invoice2DataAdapter(IntegrationAdapter):
    """Tier 2: invoice2data template extraction over OCR text."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "invoice2data")


class TrafilaturaAdapter(IntegrationAdapter):
    """Tier 1: trafilatura main-content extraction and metadata."""

    async def probe(self) -> AdapterResult:
        return u.in_process("trafilatura", package="trafilatura")

    async def self_test(self) -> AdapterResult:
        html = (
            "<html><head><title>Harness</title></head><body><nav>skip</nav>"
            "<article><h1>Report</h1><p>Invoice due 2026-12-09 for 420 USD.</p></article>"
            "<footer>skip</footer></body></html>"
        )
        try:
            import trafilatura

            text = trafilatura.extract(html, include_comments=False) or ""
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        if "Invoice due" not in text:
            return AdapterResult(False, HealthState.DEGRADED, "extraction lost the article body")
        return AdapterResult(True, HealthState.ACTIVE, "article extracted", data={"text": text})

    async def action_extract(self, html: str = "", url: str = "", **_: Any) -> AdapterResult:
        import trafilatura

        if not html and url:
            html = trafilatura.fetch_url(url) or ""
        if not html:
            return AdapterResult(False, HealthState.DEGRADED, "html or url is required")
        text = trafilatura.extract(html) or ""
        return AdapterResult(
            bool(text),
            HealthState.ACTIVE if text else HealthState.DEGRADED,
            "extracted" if text else "no main content found",
            data={"text": text},
        )


class ArchiveBoxAdapter(IntegrationAdapter):
    """Tier 3: ArchiveBox CLI/HTTP for durable web snapshots."""

    requires = ("ARCHIVEBOX_URL",)

    async def probe(self) -> AdapterResult:
        base = u.env("ARCHIVEBOX_URL")
        if base:
            # ArchiveBox 0.7 has no unauthenticated /api/v1/core/ route; the
            # server's own healthcheck probes the root (302 -> login page).
            result = await u.http_probe(base.rstrip("/") + "/")
            if result.ok:
                result.detail = "archivebox server reachable"
            return result
        path = u.binary("archivebox")
        if path:
            return AdapterResult(True, HealthState.ACTIVE, f"archivebox CLI at {path}")
        return AdapterResult(
            False, HealthState.READY_NEEDS_CONFIG, "set ARCHIVEBOX_URL or install archivebox"
        )
