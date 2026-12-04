"""Shared, side-effect-free probes used by integration adapters."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

from harness.core.adapters import AdapterResult, HealthState

WORKSPACE = Path(__file__).resolve().parents[2]


def module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def binary(name: str) -> str | None:
    return shutil.which(name)


def env(name: str) -> str:
    return os.environ.get(name, "").strip()


def in_process(name: str, *, package: str | None = None) -> AdapterResult:
    """Tier 1 probe: the library must be importable in the core venv."""
    if module_available(name):
        try:
            module = __import__(name)
            version = getattr(module, "__version__", "")
            return AdapterResult(
                ok=True,
                state=HealthState.ACTIVE,
                detail=f"{name} importable{(' ' + version) if version else ''}",
            )
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(
                ok=False, state=HealthState.DEGRADED, detail=f"import failed: {exc}"
            )
    hint = f"; pip install {package}" if package else ""
    return AdapterResult(
        ok=False, state=HealthState.READY_NEEDS_CONFIG, detail=f"{name} not installed{hint}"
    )


async def http_probe(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    json_body: dict[str, Any] | None = None,
    expect_json: bool = False,
    timeout: float = 4.0,
) -> AdapterResult:
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.request(method, url, headers=headers, json=json_body)
    except Exception as exc:  # noqa: BLE001
        return AdapterResult(
            ok=False,
            state=HealthState.READY_NEEDS_CONFIG,
            detail=f"unreachable: {type(exc).__name__}",
        )
    if response.status_code >= 400:
        return AdapterResult(
            ok=False,
            state=HealthState.READY_NEEDS_CONFIG,
            detail=f"HTTP {response.status_code} from {url}",
        )
    data: Any = None
    if expect_json:
        try:
            data = response.json()
        except ValueError:
            data = None
    return AdapterResult(
        ok=True,
        state=HealthState.ACTIVE,
        detail=f"HTTP {response.status_code}",
        data=data,
    )


def tcp_probe(host: str, port: int, timeout: float = 2.0) -> AdapterResult:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError as exc:
        return AdapterResult(
            ok=False, state=HealthState.READY_NEEDS_CONFIG, detail=f"tcp {host}:{port} {exc}"
        )
    return AdapterResult(ok=True, state=HealthState.ACTIVE, detail=f"tcp {host}:{port} open")


def sidecar_python(venv_name: str) -> Path | None:
    python = WORKSPACE / ".venvs" / venv_name / "Scripts" / "python.exe"
    if not python.is_file():
        python = WORKSPACE / ".venvs" / venv_name / "bin" / "python"
    return python if python.is_file() else None


async def sidecar_probe(venv_name: str, module: str) -> AdapterResult:
    """Tier 2 probe: is the module present inside the isolated worker venv?

    This locates the module with find_spec instead of importing it. Importing
    the ML stack costs 4-17s per package, and fifteen of those per sweep is what
    used to stall the shared event loop; a real import is covered by self_test.
    The check runs in a worker thread so even interpreter startup stays off-loop.
    """
    python = sidecar_python(venv_name)
    if python is None:
        return AdapterResult(
            ok=False,
            state=HealthState.SIDECAR_STOPPED,
            detail=f"worker venv .venvs/{venv_name} not created",
        )
    code = (
        "import importlib.util, sys; "
        f"sys.exit(0 if importlib.util.find_spec({module!r}) else 1)"
    )
    try:
        completed = await asyncio.to_thread(
            subprocess.run,
            [str(python), "-c", code],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return AdapterResult(
            ok=False, state=HealthState.SIDECAR_STOPPED, detail="sidecar probe timed out"
        )
    if completed.returncode != 0:
        return AdapterResult(
            ok=False,
            state=HealthState.SIDECAR_STOPPED,
            detail=f"{module} not importable in .venvs/{venv_name}",
        )
    return AdapterResult(
        ok=True, state=HealthState.ACTIVE, detail=f"{module} present in .venvs/{venv_name}"
    )


async def run_sidecar(
    venv_name: str, code: str, payload: dict[str, Any] | None = None
) -> AdapterResult:
    """Execute a short JSON-in/JSON-out script in a worker venv, off the loop."""
    import json

    python = sidecar_python(venv_name)
    if python is None:
        return AdapterResult(
            ok=False,
            state=HealthState.SIDECAR_STOPPED,
            detail=f"worker venv .venvs/{venv_name} not created",
        )
    try:
        completed = await asyncio.to_thread(
            subprocess.run,
            [str(python), "-c", code],
            input=json.dumps(payload or {}),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return AdapterResult(
            ok=False, state=HealthState.SIDECAR_STOPPED, detail="sidecar call timed out"
        )
    if completed.returncode != 0:
        return AdapterResult(
            ok=False,
            state=HealthState.DEGRADED,
            detail=(completed.stderr or completed.stdout).strip()[:400],
        )
    try:
        data = json.loads(completed.stdout.strip() or "{}")
    except json.JSONDecodeError:
        data = {"raw": completed.stdout.strip()[:400]}
    return AdapterResult(ok=True, state=HealthState.ACTIVE, detail="sidecar call ok", data=data)


def python_ok() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"


def require_env(names: list[str]) -> AdapterResult | None:
    """Return a ready-needs-config result if any env var is missing."""
    missing = [name for name in names if not env(name)]
    if missing:
        return AdapterResult(
            ok=False,
            state=HealthState.READY_NEEDS_CONFIG,
            detail="set " + ", ".join(missing),
        )
    return None


async def gather_limited(coros: list[Any], limit: int = 8) -> list[Any]:
    semaphore = asyncio.Semaphore(limit)

    async def run(coro: Any) -> Any:
        async with semaphore:
            return await coro

    return await asyncio.gather(*(run(coro) for coro in coros))
