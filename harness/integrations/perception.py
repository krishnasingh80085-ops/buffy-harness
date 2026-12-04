"""Screen, clipboard, audio, speech and extraction integrations."""

from __future__ import annotations

from typing import Any

from harness.core.adapters import AdapterResult, HealthState, IntegrationAdapter
from harness.integrations import _util as u


class PyGetWindowAdapter(IntegrationAdapter):
    """Tier 1: foreground window titles for screen perception."""

    async def probe(self) -> AdapterResult:
        return u.in_process("pygetwindow", package="pygetwindow")

    async def self_test(self) -> AdapterResult:
        try:
            import pygetwindow

            titles = [title for title in pygetwindow.getAllTitles() if title.strip()]
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        return AdapterResult(True, HealthState.ACTIVE, f"{len(titles)} window(s) visible",
                             data={"count": len(titles), "sample": titles[:5]})


class PyperclipAdapter(IntegrationAdapter):
    """Tier 1: clipboard access (read-only by default)."""

    async def probe(self) -> AdapterResult:
        return u.in_process("pyperclip", package="pyperclip")

    async def self_test(self) -> AdapterResult:
        try:
            import pyperclip

            text = pyperclip.paste()
            ok = callable(pyperclip.copy) and isinstance(text, str)
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        return AdapterResult(ok, HealthState.ACTIVE if ok else HealthState.DEGRADED,
                             f"clipboard readable ({len(text)} chars; contents not returned)")

    async def action_read(self, **_: Any) -> AdapterResult:
        import pyperclip

        text = pyperclip.paste()
        return AdapterResult(True, HealthState.ACTIVE, f"{len(text)} chars read",
                             data={"text": text})


class MSSAdapter(IntegrationAdapter):
    """Tier 1: fast screen capture for pre-meeting dossiers."""

    async def probe(self) -> AdapterResult:
        return u.in_process("mss", package="mss")

    async def action_capture(self, **_: Any) -> AdapterResult:
        import mss

        target = self.config.state_dir / "capture.png"
        with mss.mss() as screen:
            monitor = screen.monitors[1] if len(screen.monitors) > 1 else screen.monitors[0]
            screen.shot(mon=monitor, output=str(target))
        size = target.stat().st_size if target.exists() else 0
        return AdapterResult(size > 0, HealthState.ACTIVE if size else HealthState.DEGRADED,
                             f"captured {size} bytes to {target.name}",
                             data={"path": str(target), "bytes": size})


class DateparserAdapter(IntegrationAdapter):
    """Tier 1: natural-language deadlines and promise dates."""

    async def probe(self) -> AdapterResult:
        return u.in_process("dateparser", package="dateparser")

    async def self_test(self) -> AdapterResult:
        try:
            import dateparser

            parsed = dateparser.parse("tomorrow at 5pm")
        except Exception as exc:  # noqa: BLE001
            return AdapterResult(False, HealthState.DEGRADED, f"{type(exc).__name__}: {exc}")
        if parsed is None:
            return AdapterResult(False, HealthState.DEGRADED, "could not parse 'tomorrow at 5pm'")
        return AdapterResult(True, HealthState.ACTIVE, f"parsed to {parsed.isoformat()}",
                             data={"iso": parsed.isoformat()})

    async def action_parse(self, text: str = "", **_: Any) -> AdapterResult:
        import dateparser

        parsed = dateparser.parse(text) if text else None
        return AdapterResult(parsed is not None,
                             HealthState.ACTIVE if parsed else HealthState.DEGRADED,
                             parsed.isoformat() if parsed else f"no date in {text!r}",
                             data={"iso": parsed.isoformat() if parsed else None})


class ScreenpipeAdapter(IntegrationAdapter):
    """Tier 3: screenpipe local API for ambient screen history."""

    async def probe(self) -> AdapterResult:
        configured = u.env("SCREENPIPE_URL")
        base = configured or "http://127.0.0.1:3030"
        result = await u.http_probe(base.rstrip("/") + "/health")
        if not result.ok and not configured:
            # Not configured and not running: a setup gap, not a degradation.
            result.state = HealthState.READY_NEEDS_CONFIG
            result.detail = "screenpipe not running; start it or set SCREENPIPE_URL"
        return result


class OpenWakeWordAdapter(IntegrationAdapter):
    """Tier 2: openWakeWord ambient wake-word detection."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "openwakeword")


class SileroVADAdapter(IntegrationAdapter):
    """Tier 2: Silero VAD speech boundary detection."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "silero_vad")


class PipecatAdapter(IntegrationAdapter):
    """Tier 2: Pipecat voice pipeline for outbound telephony."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "pipecat")


class TwilioAdapter(IntegrationAdapter):
    """Tier 3: Twilio account connectivity (no messages sent by health checks)."""

    requires = ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER")

    async def probe(self) -> AdapterResult:
        missing = u.require_env(["TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
                                 "TWILIO_FROM_NUMBER"])
        if missing:
            return missing
        sid = u.env("TWILIO_ACCOUNT_SID")
        import base64

        token = base64.b64encode(
            f"{sid}:{u.env('TWILIO_AUTH_TOKEN')}".encode()
        ).decode()
        return await u.http_probe(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json",
            headers={"Authorization": f"Basic {token}"},
            expect_json=True,
        )


class SpacyAdapter(IntegrationAdapter):
    """Tier 2: spaCy promise/deadline entity extraction."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "spacy")


class SklearnAdapter(IntegrationAdapter):
    """Tier 2: scikit-learn uncertainty calibration."""

    async def probe(self) -> AdapterResult:
        return await u.sidecar_probe("ml-perception", "sklearn")

    async def self_test(self) -> AdapterResult:
        code = (
            "import json\n"
            "from sklearn.linear_model import LogisticRegression\n"
            "from sklearn.datasets import make_classification\n"
            "X, y = make_classification(n_samples=80, n_features=4, random_state=7)\n"
            "clf = LogisticRegression(max_iter=200).fit(X, y)\n"
            "p = clf.predict_proba(X[:1])[0].max()\n"
            "print(json.dumps({'confidence': float(p)}))\n"
        )
        return await u.run_sidecar("ml-perception", code)
