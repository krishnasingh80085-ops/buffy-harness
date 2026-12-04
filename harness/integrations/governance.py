"""RBAC, policy, PII, audit and SQL-safety integrations."""

from __future__ import annotations

from typing import Any

from harness.core.adapters import AdapterResult, HealthState, IntegrationAdapter
from harness.integrations import _util as u

_MODEL = [
    ("r", "r", "sub, obj, act"),
    ("p", "p", "sub, obj, act"),
    ("e", "e", "some(where (p.eft == allow))"),
    ("m", "m", "r.sub == p.sub && r.obj == p.obj && r.act == p.act"),
]


class CasbinAdapter(IntegrationAdapter):
    """Tier 1: Casbin RBAC model for agent roles and trust tiers."""

    async def probe(self) -> AdapterResult:
        return u.in_process("casbin", package="casbin")

    def _enforcer(self):
        from casbin import Enforcer
        from casbin.model import Model

        model = Model()
        for section, key, value in _MODEL:
            model.add_def(section, key, value)
        enforcer = Enforcer(model)
        enforcer.add_policy("owner", "*", "*")
        enforcer.add_policy("agent", "proposal", "read")
        enforcer.add_policy("agent", "proposal", "create")
        enforcer.add_policy("observer", "proposal", "read")
        return enforcer

    async def self_test(self) -> AdapterResult:
        try:
            enforcer = self._enforcer()
            allowed = enforcer.enforce("agent", "proposal", "create")
            denied = enforcer.enforce("observer", "proposal", "create")
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        ok = bool(allowed) and not bool(denied)
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             "RBAC allow/deny matrix correct")

    async def action_check(self, role: str = "agent", obj: str = "proposal",
                           act: str = "read", **_: Any) -> AdapterResult:
        enforcer = self._enforcer()
        allowed = bool(enforcer.enforce(role, obj, act))
        return AdapterResult(True, HealthState.ACTIVE,
                             f"{role} {'may' if allowed else 'may not'} {act} {obj}",
                             data={"allowed": allowed})


class OPAAdapter(IntegrationAdapter):
    """Tier 3: Open Policy Agent decisions for progressive trust."""

    requires = ("OPA_URL",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["OPA_URL"])
        if missing:
            return missing
        base = u.env("OPA_URL").rstrip("/")
        return await u.http_probe(f"{base}/health")

    async def action_decide(self, input_doc: dict[str, Any] | None = None,
                            path: str = "harness/allow", **_: Any) -> AdapterResult:
        base = u.env("OPA_URL").rstrip("/")
        result = await u.http_probe(
            f"{base}/v1/data/{path.strip('/')}",
            method="POST",
            json_body={"input": input_doc or {}},
            expect_json=True,
        )
        if result.ok and isinstance(result.data, dict):
            result.detail = f"decision: {result.data.get('result')}"
        return result


class PresidioAdapter(IntegrationAdapter):
    """Tier 2: Presidio PII/DLP analysis for outbound text."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "presidio_analyzer")

    async def action_analyze(self, text: str = "", **_: Any) -> AdapterResult:
        code = (
            "import json,sys\n"
            "data = json.load(sys.stdin)\n"
            "from presidio_analyzer import AnalyzerEngine\n"
            "engine = AnalyzerEngine()\n"
            "results = engine.analyze(text=data.get('text',''), language='en')\n"
            "print(json.dumps([{'type': r.entity_type, 'start': r.start, 'end': r.end,\n"
            "                   'score': r.score} for r in results]))\n"
        )
        return await u.run_sidecar("ml-perception", code, {"text": text})


class ImmudbAdapter(IntegrationAdapter):
    """Tier 3: immudb tamper-evident audit mirror."""

    requires = ("IMMUDB_ADDRESS",)

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["IMMUDB_ADDRESS"])
        if missing:
            return missing
        address = u.env("IMMUDB_ADDRESS")
        host, _, port = address.rpartition(":")
        if not host:
            host, port = address, "3322"
        return u.tcp_probe(host, int(port) if port.isdigit() else 3322)


class SqlglotAdapter(IntegrationAdapter):
    """Tier 1: parse and harden SQL before it reaches a datastore."""

    BLOCKED = {"DROP", "ALTER", "TRUNCATE", "GRANT", "ATTACH"}

    async def probe(self) -> AdapterResult:
        return u.in_process("sqlglot", package="sqlglot")

    async def self_test(self) -> AdapterResult:
        allowed = self._validate("SELECT id FROM invoices WHERE due < date('now')")
        blocked = self._validate("DELETE FROM invoices")
        ok = allowed["ok"] and not blocked["ok"]
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             "parser accepted a WHERE query and blocked an unbounded DELETE",
                             data={"allowed": allowed, "blocked": blocked})

    def _validate(self, sql: str) -> dict[str, Any]:
        import sqlglot
        from sqlglot import exp

        statements = sqlglot.parse(sql, read="sqlite")
        if not statements:
            return {"ok": False, "reason": "empty statement"}
        for statement in statements:
            head = statement.key.upper()
            if head in self.BLOCKED:
                return {"ok": False, "reason": f"{head} is blocked by policy"}
            if isinstance(statement, (exp.Update, exp.Delete)) and not statement.args.get("where"):
                return {"ok": False, "reason": f"{head} without WHERE is blocked"}
        tables = sorted({table.name for table in statements[0].find_all(exp.Table)})
        return {"ok": True, "reason": "statement allowed", "tables": tables,
                "statement": statements[0].key.upper()}

    async def action_validate(self, sql: str = "", **_: Any) -> AdapterResult:
        if not sql:
            return AdapterResult(False, HealthState.DEGRADED, "sql is required")
        verdict = self._validate(sql)
        return AdapterResult(verdict["ok"],
                             HealthState.ACTIVE if verdict["ok"] else HealthState.DEGRADED,
                             verdict["reason"], data=verdict)
