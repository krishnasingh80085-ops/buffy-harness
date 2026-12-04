"""Self-evaluation harness: deterministic graders plus optional external eval adapters.

The built-in suite exercises the harness's own contract (registry size, MCP handshake, tool
dispatch, approval lifecycle) so a regression shows up as a failing case rather than a
vibe. DeepEval / Promptfoo / Inspect AI are used by their adapters when installed; this
module never claims a model-quality score it did not compute.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(slots=True)
class EvalCase:
    id: str
    name: str
    run: Callable[[], Any]
    expect: str = "truthy"  # truthy | exact | contains | regex | json_keys
    expected: Any = None
    tags: list[str] = field(default_factory=list)


@dataclass(slots=True)
class CaseResult:
    id: str
    name: str
    passed: bool
    detail: str
    seconds: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "passed": self.passed,
            "detail": self.detail, "seconds": round(self.seconds, 4),
        }


def _grade(case: EvalCase, value: Any) -> tuple[bool, str]:
    if case.expect == "truthy":
        return bool(value), f"value={value!r}"
    if case.expect == "exact":
        return value == case.expected, f"expected {case.expected!r}, got {value!r}"
    if case.expect == "contains":
        ok = str(case.expected) in str(value)
        return ok, f"{case.expected!r} {'found' if ok else 'missing'}"
    if case.expect == "regex":
        ok = bool(re.search(str(case.expected), str(value)))
        return ok, f"pattern {case.expected!r} {'matched' if ok else 'did not match'}"
    if case.expect == "json_keys":
        try:
            payload = json.loads(value) if isinstance(value, str) else value
            missing = [k for k in (case.expected or []) if k not in payload]
            return not missing, f"missing keys: {missing}" if missing else "all keys present"
        except (json.JSONDecodeError, TypeError):
            return False, "value was not JSON"
    return False, f"unknown grader {case.expect!r}"


class EvalSuite:
    def __init__(self, name: str, cases: list[EvalCase] | None = None) -> None:
        self.name = name
        self.cases = cases or []

    def add(self, case: EvalCase) -> None:
        self.cases.append(case)

    def run(self) -> dict[str, Any]:
        started = time.time()
        results: list[CaseResult] = []
        for case in self.cases:
            began = time.perf_counter()
            try:
                value = case.run()
                passed, detail = _grade(case, value)
            except Exception as exc:  # noqa: BLE001 - a crashing case is a failing case
                passed, detail = False, f"{type(exc).__name__}: {exc}"
            results.append(
                CaseResult(id=case.id, name=case.name, passed=passed, detail=detail,
                           seconds=time.perf_counter() - began)
            )
        passed = sum(1 for r in results if r.passed)
        return {
            "suite": self.name,
            "total": len(results),
            "passed": passed,
            "failed": len(results) - passed,
            "ok": passed == len(results) and bool(results),
            "seconds": round(time.time() - started, 3),
            "results": [r.as_dict() for r in results],
        }


def builtin_suite(harness: Any) -> EvalSuite:
    """Contract tests over live harness objects. Never asserts more than it checks."""
    suite = EvalSuite("harness-contract")

    def registry_size() -> int:
        return len(harness.supervisor.registry.entries)

    def all_implemented() -> int:
        return sum(1 for row in harness.supervisor.registry.entries if row.implemented)

    def status_rows() -> int:
        return len(harness.supervisor.snapshot())

    def mcp_tool_count() -> int:
        from harness.orchestration.bridge import TOOLS
        return len(TOOLS)

    def memory_roundtrip() -> bool:
        memory_id = harness.memory.remember("eval roundtrip probe", kind="eval",
                                            tags=["eval", "probe"])
        hits = harness.memory.recall("roundtrip", limit=5)
        found = any(hit.id == memory_id for hit in hits)
        harness.memory.forget(memory_id)
        return found

    def kill_switch_roundtrip() -> bool:
        before = harness.governance.kill_switch.read().paused
        harness.governance.kill_switch.set(True, reason="eval probe", actor="evals")
        engaged = harness.governance.kill_switch.read().paused
        harness.governance.kill_switch.set(before, reason="", actor="evals")
        restored = harness.governance.kill_switch.read().paused == before
        return engaged and restored

    def audit_chain() -> bool:
        ok, _detail = harness.governance.audit.verify_chain()
        return ok

    def sql_guard() -> str:
        guard = harness.governance.sql
        verdicts = [
            guard.inspect("SELECT 1").allowed,
            not guard.inspect("DROP TABLE users").allowed,
            not guard.inspect("SELECT 1; DROP TABLE x").allowed,
        ]
        return "all-refused-as-expected" if all(verdicts) else f"unexpected={verdicts}"

    def pii_filter() -> bool:
        report = harness.governance.pii.redact("mail me at a@b.co and use sk-" + "x" * 20)
        return "email" in report.findings and "api_key" in report.findings

    suite.add(EvalCase("reg-63", "registry has 63 rows", registry_size, "exact", 63))
    suite.add(EvalCase("reg-impl", "all 63 rows implemented", all_implemented, "exact", 63))
    suite.add(EvalCase("status-63", "health matrix has 63 rows", status_rows, "exact", 63))
    suite.add(EvalCase("mcp-tools", "MCP exposes 8 tools", mcp_tool_count, "exact", 8))
    suite.add(EvalCase("mem", "memory write/recall roundtrip", memory_roundtrip))
    suite.add(EvalCase("kill", "kill switch roundtrip", kill_switch_roundtrip))
    suite.add(EvalCase("audit", "audit hash chain verifies", audit_chain))
    suite.add(EvalCase("sql", "SQL guard refuses unsafe statements", sql_guard,
                       "exact", "all-refused-as-expected"))
    suite.add(EvalCase("pii", "PII filter finds email and key", pii_filter))
    return suite
