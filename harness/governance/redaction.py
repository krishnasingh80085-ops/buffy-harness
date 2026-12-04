"""PII / DLP filter applied to anything leaving the trust boundary.

Runs before an outbound model call or external action. This is the deterministic local
guard; the Presidio adapter adds NER-based detection on top when its sidecar venv exists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
    "phone": re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s.\-]?)?(?:\(?\d{3}\)?[\s.\-]?)\d{3}[\s.\-]?\d{4}(?!\d)"),
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "credit_card": re.compile(r"\b(?:\d[ \-]?){13,19}\b"),
    "api_key": re.compile(r"\b(?:sk|pk|ghp|gho|xox[baprs])[-_][A-Za-z0-9_\-]{16,}\b"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}

SECRET_ENV = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)


@dataclass(slots=True)
class RedactionReport:
    text: str
    findings: dict[str, int] = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        return not self.findings

    def as_dict(self) -> dict[str, Any]:
        return {"findings": self.findings, "clean": self.clean}


class PIIFilter:
    def __init__(self, placeholder: str = "[REDACTED:{kind}]") -> None:
        self.placeholder = placeholder

    def scan(self, text: str) -> dict[str, int]:
        findings: dict[str, int] = {}
        for kind, pattern in PATTERNS.items():
            count = len(pattern.findall(text or ""))
            if count:
                findings[kind] = count
        return findings

    def redact(self, text: str) -> RedactionReport:
        text = text or ""
        findings: dict[str, int] = {}
        for kind, pattern in PATTERNS.items():
            text, count = pattern.subn(self.placeholder.format(kind=kind), text)
            if count:
                findings[kind] = count
        return RedactionReport(text=text, findings=findings)

    def scrub_env(self, payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Drop any key that looks like a credential before logging or exporting."""
        removed: list[str] = []
        clean: dict[str, Any] = {}
        for key, value in (payload or {}).items():
            if SECRET_ENV.search(str(key)):
                removed.append(str(key))
                continue
            clean[key] = value
        return clean, removed
