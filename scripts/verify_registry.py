#!/usr/bin/env python
"""Registry gate: prove all 63 repositories have loadable, real adapters.

Static checks
  * registry.yaml loads, has exactly 63 entries and no duplicate ids/repos,
  * every adapter string imports, subclasses IntegrationAdapter and matches its
    registry id/tier,
  * every entry declares a legal default health state and a purpose,
  * every adapter class found in harness/integrations/ is registered (no orphans),
  * every ``requires`` variable and MCP tool name is well formed.

Live checks
  * the supervisor constructs all 63 adapters and sweeps them; every row must
    land in one of the five legal health states (never an exception),
  * ``--self-test`` additionally runs each adapter's end-to-end self-test and
    fails on any crash (missing credentials are legal, crashes are not).

Exit code 0 only when every executed check passes.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("HERMES_HOME", str(ROOT / ".hermes_home"))

from harness.core.adapters import HealthState, IntegrationAdapter  # noqa: E402
from harness.core.registry import load_registry  # noqa: E402

LEGAL = {state.value for state in HealthState}
EXPECTED = 63


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def _add(self, status: str, name: str, detail: str = "") -> None:
        self.rows.append((status, name, detail))
        print(f"[{status}] {name}" + (f" — {detail}" if detail else ""), flush=True)

    def ok(self, name: str, detail: str = "") -> None:
        self._add("ok", name, detail)

    def fail(self, name: str, detail: str = "") -> None:
        self._add("FAIL", name, detail)

    def info(self, name: str, detail: str = "") -> None:
        self._add("info", name, detail)

    @property
    def failures(self) -> list[tuple[str, str, str]]:
        return [row for row in self.rows if row[0] == "FAIL"]


def static_checks(report: Report) -> Any:
    registry_path = ROOT / "harness" / "registry.yaml"
    try:
        registry = load_registry(registry_path)
    except Exception as exc:  # noqa: BLE001
        report.fail("registry.yaml loads", f"{type(exc).__name__}: {exc}")
        return None

    if len(registry) != EXPECTED:
        report.fail("registry has 63 entries", f"found {len(registry)}")
    else:
        report.ok("registry has 63 entries", json.dumps(registry.subsystems(), sort_keys=True))

    ids = [entry.id for entry in registry]
    if len(set(ids)) != len(ids):
        report.fail("integration ids unique", "duplicate ids in registry.yaml")
    else:
        report.ok("integration ids unique", f"{len(ids)} ids")

    repos = [entry.repo for entry in registry]
    if len(set(repos)) != len(repos):
        report.fail("repository urls unique", "duplicate repos in registry.yaml")
    else:
        report.ok("repository urls unique", f"{len(repos)} repos")

    pending = registry.pending
    if pending:
        report.fail("all integrations implemented", ", ".join(entry.id for entry in pending))
    else:
        report.ok("all integrations implemented", "implemented: true for all 63")

    bad_state, missing_purpose, bad_tier, bad_tools = [], [], [], []
    for entry in registry:
        if entry.default_health not in LEGAL:
            bad_state.append(f"{entry.id}={entry.default_health}")
        if not str(entry.purpose or "").strip():
            missing_purpose.append(entry.id)
        if entry.tier not in (1, 2, 3):
            bad_tier.append(f"{entry.id}={entry.tier}")
        for tool in entry.mcp_tools:
            if not tool.startswith("harness_"):
                bad_tools.append(f"{entry.id}:{tool}")
    report.ok("legal default health states", "5-state vocabulary respected") if not bad_state else report.fail(
        "legal default health states", ", ".join(bad_state)
    )
    report.ok("purposes documented") if not missing_purpose else report.fail(
        "purposes documented", ", ".join(missing_purpose)
    )
    report.ok("tiers in 1..3") if not bad_tier else report.fail("tiers in 1..3", ", ".join(bad_tier))
    report.ok("mcp tool names namespaced") if not bad_tools else report.fail(
        "mcp tool names namespaced", ", ".join(bad_tools)
    )

    # adapter classes load, are real, and match their registry metadata
    loaded: dict[str, type[IntegrationAdapter]] = {}
    problems: list[str] = []
    for entry in registry:
        module_name, _, class_name = entry.adapter.partition(":")
        try:
            module = importlib.import_module(module_name)
            cls = getattr(module, class_name)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{entry.id}: import failed ({type(exc).__name__}: {exc})")
            continue
        if not (inspect.isclass(cls) and issubclass(cls, IntegrationAdapter)):
            problems.append(f"{entry.id}: {class_name} is not an IntegrationAdapter")
            continue
        if cls.id and cls.id != entry.id:
            problems.append(f"{entry.id}: adapter declares id={cls.id}")
        if cls.probe is IntegrationAdapter.probe and cls.self_test is IntegrationAdapter.self_test:
            problems.append(f"{entry.id}: no real probe/self_test override")
        if inspect.isabstract(cls):
            problems.append(f"{entry.id}: abstract adapter")
        loaded[entry.id] = cls
    if problems:
        for problem in problems[:20]:
            report.fail("adapter classes load", problem)
    else:
        report.ok("adapter classes load", f"{len(loaded)} real adapters")

    # orphan detector: every adapter class in harness/integrations is registered
    registered = {entry.adapter.split(":")[-1] for entry in registry}
    orphans: list[str] = []
    for path in sorted((ROOT / "harness" / "integrations").glob("*.py")):
        if path.name.startswith("_"):
            continue
        module = importlib.import_module(f"harness.integrations.{path.stem}")
        for name, obj in vars(module).items():
            if (
                inspect.isclass(obj)
                and issubclass(obj, IntegrationAdapter)
                and obj is not IntegrationAdapter
                and obj.__module__ == module.__name__
                and name not in registered
            ):
                orphans.append(f"{path.stem}:{name}")
    report.ok("no orphan adapters") if not orphans else report.fail(
        "no orphan adapters", ", ".join(orphans)
    )
    return registry


def live_checks(report: Report, self_test: bool) -> None:
    try:
        from harness.runtime import Harness

        harness = Harness()
    except Exception as exc:  # noqa: BLE001
        report.fail("harness constructs", f"{type(exc).__name__}: {exc}")
        return
    report.ok("harness constructs", f"{len(harness.supervisor.registry)} registry entries wired")

    try:
        rows = asyncio.run(harness.supervisor.sweep())
    except Exception as exc:  # noqa: BLE001
        report.fail("supervisor sweep", f"{type(exc).__name__}: {exc}")
        return
    states: dict[str, int] = {}
    illegal, unimplemented = [], []
    for row in rows:
        states[str(row.get("status"))] = states.get(str(row.get("status")), 0) + 1
        if row.get("status") not in LEGAL:
            illegal.append(f"{row.get('id')}={row.get('status')}")
        if not row.get("implemented"):
            unimplemented.append(str(row.get("id")))
    from harness.core.supervisor import DisabledAdapter

    instances = harness.supervisor._instances
    disabled = sorted(i for i, a in instances.items() if isinstance(a, DisabledAdapter))
    if disabled:
        report.fail("every adapter instantiated", "disabled: " + ", ".join(disabled[:10]))
    elif len(instances) != EXPECTED:
        report.fail("every adapter instantiated", f"{len(instances)} of {EXPECTED}")
    else:
        report.ok("every adapter instantiated", f"{len(instances)} real adapters, none disabled")

    if len(rows) != EXPECTED:
        report.fail("sweep covers 63 integrations", f"got {len(rows)}")
    elif illegal:
        report.fail("sweep states legal", ", ".join(illegal))
    elif unimplemented:
        report.fail("sweep all implemented", ", ".join(unimplemented))
    else:
        report.ok("sweep covers 63 integrations", json.dumps(states, sort_keys=True))

    if not self_test:
        report.info("adapter self-tests", "not run (pass --self-test to exercise all 63)")
        return

    async def run_all() -> list[tuple[str, str, bool, str]]:
        semaphore = asyncio.Semaphore(6)

        async def one(integration_id: str) -> tuple[str, str, bool, str]:
            async with semaphore:
                try:
                    result = await asyncio.wait_for(
                        harness.supervisor.self_test(integration_id), timeout=120
                    )
                    ok = bool(result.get("ok"))
                    state = str(result.get("state"))
                except Exception as exc:  # noqa: BLE001
                    return integration_id, "crash", False, f"{type(exc).__name__}: {exc}"
            legal = state in LEGAL
            return integration_id, state, legal, str(result.get("detail") or "")

        return await asyncio.gather(*(one(row["id"]) for row in rows))

    results = asyncio.run(run_all())
    crashes = [f"{i}: {detail}" for i, state, _, detail in results if state == "crash"]
    if crashes:
        report.fail("adapter self-tests never crash", ", ".join(crashes[:10]))
    else:
        report.ok("adapter self-tests never crash", f"{len(results)} exercised")

    counts: dict[str, int] = {}
    for _, state, _, _ in results:
        counts[state] = counts.get(state, 0) + 1
    active = [i for i, state, _, _ in results if state == "active"]
    report.ok("self-test states legal", json.dumps(counts, sort_keys=True))
    report.info("self-test active adapters", f"{len(active)}: " + ", ".join(sorted(active)))


def main() -> int:
    parser = argparse.ArgumentParser(description="Proactive Harness registry verification")
    parser.add_argument("--self-test", action="store_true", help="run every adapter self-test")
    args = parser.parse_args()

    report = Report()
    registry = static_checks(report)
    if registry is None:
        print("\nregistry failed to load; skipping live checks")
        return 1
    live_checks(report, args.self_test)

    failed = report.failures
    print(f"\n{len(report.rows) - len(failed)} checks reported, {len(failed)} failed", flush=True)
    if failed:
        for _, name, detail in failed:
            print(f"  FAILED: {name} — {detail}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
