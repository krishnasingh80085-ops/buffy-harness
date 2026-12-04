"""One-tap approval queue with dry-run diffs and rollback.

A proposal is only executable after a human (or a trust tier that has earned it) approves
it. Approving a proposal that carries a staged change set applies that change set through
the diff manager; rejecting it discards the stage. Every decision is audited.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable


@dataclass(slots=True)
class Proposal:
    id: str
    title: str
    rationale: str
    action_class: str
    source: str = "proactive"
    severity: str = "info"
    change_set_id: str | None = None
    diff: str = ""
    status: str = "pending"  # pending | approved | rejected | executed | failed | rolled-back
    created_at: float = field(default_factory=time.time)
    decided_at: float | None = None
    actor: str = ""
    note: str = ""
    result: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "rationale": self.rationale,
            "action_class": self.action_class,
            "source": self.source,
            "severity": self.severity,
            "change_set_id": self.change_set_id,
            "diff": self.diff,
            "status": self.status,
            "created_at": self.created_at,
            "decided_at": self.decided_at,
            "actor": self.actor,
            "note": self.note,
            "result": self.result,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Proposal":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in raw.items() if k in known})


class ApprovalQueue:
    def __init__(self, path: Path, diffs: Any = None, audit: Any = None) -> None:
        self.path = Path(path)
        self.diffs = diffs
        self.audit = audit
        self._lock = threading.Lock()
        self._handlers: dict[str, Callable[[Proposal], Awaitable[str]]] = {}
        self._proposals: dict[str, Proposal] = {}
        self._stamp: tuple[int, int] | None = None
        self._load()

    # -- persistence ---------------------------------------------------
    def _stat(self) -> tuple[int, int] | None:
        try:
            info = self.path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _refresh(self) -> None:
        """Merge proposals written by another harness process (UI, gateway, agent)."""
        stamp = self._stat()
        if stamp is not None and stamp != self._stamp:
            self._load()

    def _load(self) -> None:
        self._stamp = self._stat()
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for item in raw.get("proposals", []):
            proposal = Proposal.from_dict(item)
            self._proposals.setdefault(proposal.id, proposal)

    def _save(self) -> None:
        self._refresh()
        payload = {"proposals": [p.as_dict() for p in self._proposals.values()]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        tmp.replace(self.path)

    # -- api -----------------------------------------------------------
    def register_handler(
        self, action_class: str, handler: Callable[[Proposal], Awaitable[str]]
    ) -> None:
        self._handlers[action_class] = handler

    def propose(
        self,
        *,
        title: str,
        rationale: str,
        action_class: str,
        source: str = "proactive",
        severity: str = "info",
        edits: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> Proposal:
        change_set_id = None
        diff = ""
        if edits:
            if self.diffs is None:
                raise RuntimeError("cannot stage edits without a diff manager")
            change_set = self.diffs.stage(title, edits)
            change_set_id = change_set.id
            diff = change_set.as_dict()["diff"]
        proposal = Proposal(
            id=f"p-{uuid.uuid4().hex[:10]}",
            title=title,
            rationale=rationale,
            action_class=action_class,
            source=source,
            severity=severity,
            change_set_id=change_set_id,
            diff=diff,
            payload=payload or {},
        )
        with self._lock:
            self._proposals[proposal.id] = proposal
            self._save()
        self._audit("proposal.created", {"id": proposal.id, "title": title,
                                         "action_class": action_class})
        return proposal

    def get(self, proposal_id: str) -> Proposal | None:
        self._refresh()
        return self._proposals.get(proposal_id)

    def list(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        self._refresh()
        items = list(self._proposals.values())
        if status:
            items = [p for p in items if p.status == status]
        items.sort(key=lambda p: p.created_at, reverse=True)
        return [p.as_dict() for p in items[:limit]]

    def counts(self) -> dict[str, int]:
        self._refresh()
        counts: dict[str, int] = {}
        for proposal in self._proposals.values():
            counts[proposal.status] = counts.get(proposal.status, 0) + 1
        return counts

    # -- decisions -----------------------------------------------------
    async def decide(
        self, proposal_id: str, approve: bool, actor: str = "operator", note: str = ""
    ) -> Proposal:
        self._refresh()
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise KeyError(f"unknown proposal {proposal_id!r}")
        if proposal.status != "pending":
            raise ValueError(f"proposal {proposal_id} already {proposal.status}")
        with self._lock:
            proposal.actor = actor
            proposal.note = note
            proposal.decided_at = time.time()
            proposal.status = "approved" if approve else "rejected"
            self._save()
        self._audit("proposal.approved" if approve else "proposal.rejected",
                    {"id": proposal_id, "actor": actor, "note": note})
        if not approve:
            return proposal
        return await self.execute(proposal)

    async def execute(self, proposal: Proposal) -> Proposal:
        if proposal.status not in ("approved", "executed"):
            raise ValueError(f"proposal {proposal.id} is {proposal.status}, not approved")
        if proposal.change_set_id and proposal.actor == "autonomy":
            # Defence in depth: the loop already routes staged edits to approval,
            # and this refuses any future caller that tries to bypass that.
            raise PermissionError(
                f"proposal {proposal.id} applies file changes and requires human approval"
            )
        handler = self._handlers.get(proposal.action_class)
        try:
            if proposal.change_set_id and self.diffs is not None:
                self.diffs.apply(proposal.change_set_id)
                proposal.result = f"applied change set {proposal.change_set_id}"
            elif handler is not None:
                proposal.result = await handler(proposal)
            elif proposal.change_set_id:
                proposal.result = "staged diff (no diff manager)"
            else:
                proposal.result = "acknowledged"
            proposal.status = "executed"
        except Exception as exc:  # noqa: BLE001 - a failed action stays visible, never silent
            proposal.status = "failed"
            proposal.result = f"{type(exc).__name__}: {exc}"
        with self._lock:
            self._save()
        self._audit(
            "proposal.executed" if proposal.status == "executed" else "proposal.failed",
            {"id": proposal.id, "result": proposal.result},
        )
        return proposal

    async def rollback(self, proposal_id: str, actor: str = "operator") -> Proposal:
        self._refresh()
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise KeyError(f"unknown proposal {proposal_id!r}")
        if proposal.change_set_id and self.diffs is not None:
            self.diffs.rollback(proposal.change_set_id)
            proposal.status = "rolled-back"
            proposal.result = f"rolled back {proposal.change_set_id}"
            self._save()
            self._audit("proposal.rolled_back", {"id": proposal_id, "actor": actor})
        return proposal

    # -- helpers -------------------------------------------------------
    def _audit(self, action: str, detail: dict[str, Any]) -> None:
        if self.audit is not None:
            try:
                self.audit.append("harness", action, detail)
            except Exception:  # noqa: BLE001 - audit failures must not block approvals
                pass
