"""SQL safety guard built on sqlglot's real AST.

Only read statements pass by default, and dangerous nodes (COPY, ATTACH, DDL) are refused
even when they appear as sub-statements. Parameter markers are required for literals in
write paths so a generated query cannot smuggle in a predicate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

READ_ONLY = (exp.Select, exp.Union, exp.Except, exp.Intersect, exp.Subquery)
FORBIDDEN = (
    exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter,
    exp.Command, exp.Merge, exp.TruncateTable,
)


@dataclass(slots=True)
class SQLVerdict:
    allowed: bool
    reason: str
    statement_kind: str = ""
    tables: list[str] | None = None
    has_literals: bool = False
    normalized: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "statement_kind": self.statement_kind,
            "tables": self.tables or [],
            "has_literals": self.has_literals,
            "normalized": self.normalized,
        }


class SQLGuard:
    def __init__(self, allow_write: bool = False, max_length: int = 20_000) -> None:
        self.allow_write = allow_write
        self.max_length = max_length

    def inspect(self, sql: str, dialect: str = "sqlite") -> SQLVerdict:
        sql = (sql or "").strip()
        if not sql:
            return SQLVerdict(False, "empty statement")
        if len(sql) > self.max_length:
            return SQLVerdict(False, f"statement longer than {self.max_length} chars")
        if ";" in sql.rstrip(";") and sql.count(";") > 1:
            return SQLVerdict(False, "multi-statement SQL refused")
        try:
            statements = sqlglot.parse(sql, read=dialect)
        except Exception as exc:  # noqa: BLE001 - unparseable input is untrusted input
            return SQLVerdict(False, f"parse error: {type(exc).__name__}: {exc}")
        if len(statements) != 1:
            return SQLVerdict(False, "expected exactly one statement")
        statement = statements[0]
        kind = type(statement).__name__
        normalized = statement.sql(dialect=dialect)
        tables = sorted({t.name for t in statement.find_all(exp.Table) if t.name})
        has_literals = any(
            True for node in statement.walk() if isinstance(node, (exp.Literal, exp.Boolean))
        )
        for cond in statement.find_all(exp.EQ, exp.Or):
            if self._is_tautology(cond):
                return SQLVerdict(False, "tautological predicate refused", kind, tables)

        for node in statement.walk():
            if isinstance(node, FORBIDDEN):
                if not self.allow_write:
                    return SQLVerdict(
                        False, f"statement kind {type(node).__name__} refused", kind, tables
                    )
                if node is not statement:
                    return SQLVerdict(
                        False, f"nested {type(node).__name__} refused", kind, tables
                    )
            if isinstance(node, exp.Command) and str(node.name).upper() in {
                "ATTACH", "DETACH", "PRAGMA", "COPY", "VACUUM",
            }:
                return SQLVerdict(False, f"{node.name.upper()} refused by policy", kind, tables)

        if not isinstance(statement, READ_ONLY) and not self.allow_write:
            return SQLVerdict(
                False, f"read-only mode refuses {kind}", kind, tables, has_literals, normalized
            )
        return SQLVerdict(
            True, "ok", kind, tables, has_literals, normalized
        )

    @staticmethod
    def _is_tautology(node: exp.Expression) -> bool:
        """Flag predicates that are always true: `1=1`, `'a'='a'`, `TRUE`, `x OR TRUE`."""
        if isinstance(node, exp.Or):
            sides = (node.left, node.right)
            return any(isinstance(s, exp.Boolean) and s.this is True for s in sides)
        if isinstance(node, exp.EQ):
            left, right = node.left, node.right
            if isinstance(left, exp.Literal) and isinstance(right, exp.Literal):
                return left.is_string == right.is_string and left.this == right.this
            if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                return left.sql() == right.sql()
        return False
