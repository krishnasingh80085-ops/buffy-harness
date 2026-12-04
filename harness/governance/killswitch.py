"""Global pause / kill switch.

Persisted to `.harness_state/kill_switch.json` so a restart never silently resumes
autonomous actions. The UI reads and flips this file; every acting stage checks it.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class KillSwitchState:
    paused: bool = False
    reason: str = ""
    actor: str = "system"
    changed_at: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class KillSwitch:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def read(self) -> KillSwitchState:
        if not self.path.is_file():
            return KillSwitchState()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # A corrupt switch must fail closed.
            return KillSwitchState(paused=True, reason="kill switch file unreadable", actor="system")
        return KillSwitchState(
            paused=bool(raw.get("paused", False)),
            reason=str(raw.get("reason", "")),
            actor=str(raw.get("actor", "system")),
            changed_at=float(raw.get("changed_at", 0.0)),
        )

    def set(self, paused: bool, *, reason: str = "", actor: str = "operator") -> KillSwitchState:
        state = KillSwitchState(
            paused=bool(paused), reason=reason, actor=actor, changed_at=time.time()
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state.as_dict(), indent=2), encoding="utf-8")
        tmp.replace(self.path)
        return state

    def pause(self, reason: str = "operator pause", actor: str = "operator") -> KillSwitchState:
        return self.set(True, reason=reason, actor=actor)

    def resume(self, actor: str = "operator") -> KillSwitchState:
        return self.set(False, reason="", actor=actor)

    @property
    def paused(self) -> bool:
        return self.read().paused
