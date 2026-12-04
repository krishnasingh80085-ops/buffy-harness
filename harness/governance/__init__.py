"""Governance surface: one object the UI and proactive loop talk to."""

from __future__ import annotations

from typing import Any

from harness.core.audit import AuditLog
from harness.governance.budget import BudgetMeter
from harness.governance.diff import DiffManager
from harness.governance.killswitch import KillSwitch, KillSwitchState
from harness.governance.rbac import RBAC, Principal
from harness.governance.redaction import PIIFilter
from harness.governance.sqlguard import SQLGuard
from harness.governance.trust import TrustEngine

__all__ = [
    "BudgetMeter", "DiffManager", "KillSwitch", "KillSwitchState", "PIIFilter",
    "Principal", "RBAC", "SQLGuard", "TrustEngine", "Governance",
]


class Governance:
    """Wires the individual guards together with the shared audit log."""

    def __init__(self, config: Any, audit: AuditLog | None = None) -> None:
        self.config = config
        self.audit = audit or AuditLog(config.audit_file)
        self.kill_switch = KillSwitch(config.kill_switch_file)
        self.budget = BudgetMeter(config.budget_file, config.daily_budget_usd)
        self.rbac = RBAC()
        self.trust = TrustEngine(config.state_dir / "trust.json")
        self.pii = PIIFilter()
        self.sql = SQLGuard()
        self.diffs = DiffManager(config.workspace, config.state_dir)

    # -- gate ----------------------------------------------------------
    def may_act(self, actor: str, permission: str, action_class: str) -> tuple[bool, str]:
        state = self.kill_switch.read()
        if state.paused:
            return False, f"kill switch engaged: {state.reason or 'paused by operator'}"
        # ``actor`` is a role name here; resolve it explicitly so an unknown or
        # lower role is never silently upgraded to the RBAC default role.
        try:
            principal = self.rbac.principal(actor, role=actor)
        except ValueError:
            return False, f"unknown role {actor!r}"
        if not self.rbac.allowed(principal, permission):
            return False, f"role lacks {permission!r}"
        if self.trust.requires_approval(action_class):
            return False, f"trust tier {self.trust.tier(action_class)!r} requires approval"
        ok, detail = self.budget.check(0.0)
        if not ok:
            return False, detail
        return True, "allowed"

    def may_act_autonomously(self, action_class: str) -> tuple[bool, str]:
        """Gate for weight-authorized actions.

        Deliberately skips the trust-tier check: a high enough attention weight is
        the operator's standing grant of autonomy. The kill switch, RBAC and the
        budget ceiling still apply, so autonomy can never override a stop.
        """
        state = self.kill_switch.read()
        if state.paused:
            return False, f"kill switch engaged: {state.reason or 'paused by operator'}"
        if not self.rbac.allowed("operator", "run"):
            return False, "operator role lacks 'run'"
        ok, detail = self.budget.check(0.0)
        if not ok:
            return False, detail
        return True, f"weight-authorized ({action_class})"

    def set_paused(self, paused: bool, reason: str = "", actor: str = "operator") -> KillSwitchState:
        state = self.kill_switch.set(paused, reason=reason, actor=actor)
        self.audit.append(
            actor, "killswitch.set", {"paused": paused, "reason": reason}
        )
        return state

    def record_spend(self, amount_usd: float, label: str, model: str = "") -> dict[str, Any]:
        state = self.budget.record(amount_usd, label, model)
        self.audit.append(
            "harness", "budget.spend",
            {"amount_usd": amount_usd, "label": label, "model": model},
        )
        return state.as_dict()

    def snapshot(self) -> dict[str, Any]:
        chain_ok, chain_detail = self.audit.verify_chain()
        return {
            "kill_switch": self.kill_switch.read().as_dict(),
            "budget": self.budget.state().as_dict(),
            "roles": self.rbac.matrix(),
            "trust": self.trust.snapshot(),
            "audit": {"chain_ok": chain_ok, "detail": chain_detail,
                      "records": len(self.audit.read(limit=500))},
            "changesets": self.diffs.list(limit=20),
        }
