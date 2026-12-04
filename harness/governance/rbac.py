"""Role-based access control with an explicit permission matrix.

Deliberately simple and auditable: roles map to permission strings, and the gate
function is called before any state-changing action (approve, rollback, kill switch).
Casbin is the Tier-1 adapter for policy interchange; this module is the always-available
enforcement point so governance keeps working even if Casbin is absent.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"read"}),
    "collaborator": frozenset({"read", "comment", "propose"}),
    "operator": frozenset({"read", "comment", "propose", "approve", "run", "steer"}),
    "governor": frozenset(
        {"read", "comment", "propose", "approve", "run", "steer", "rollback", "killswitch"}
    ),
}

TRUST_ORDER = ("viewer", "collaborator", "operator", "governor")


@dataclass(slots=True)
class Principal:
    name: str
    role: str = "operator"

    @property
    def permissions(self) -> frozenset[str]:
        return PERMISSIONS.get(self.role, PERMISSIONS["viewer"])


class RBAC:
    def __init__(self, default_role: str = "operator") -> None:
        self.default_role = default_role

    def principal(self, name: str, role: str | None = None) -> Principal:
        role = role or self.default_role
        if role not in PERMISSIONS:
            raise ValueError(f"unknown role {role!r}; expected one of {sorted(PERMISSIONS)}")
        return Principal(name=name, role=role)

    def allowed(self, principal: Principal | str, permission: str) -> bool:
        if isinstance(principal, str):
            principal = self.principal(principal)
        return permission in principal.permissions

    def require(self, principal: Principal | str, permission: str) -> None:
        if not self.allowed(principal, permission):
            role = principal.role if isinstance(principal, Principal) else "?"
            raise PermissionError(f"role {role!r} lacks permission {permission!r}")

    def matrix(self) -> dict[str, Any]:
        return {role: sorted(perms) for role, perms in PERMISSIONS.items()}
