"""Model routing and cost accounting.

The router picks a model per task from a declared capability ladder, refuses a choice the
budget cannot fund, and records the actual spend so the UI meter is real. No call is made
here: this module decides and meters, the caller executes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ModelSpec:
    name: str
    provider: str
    input_per_1k: float
    output_per_1k: float
    strength: int  # 1 = small/fast, 3 = frontier
    context: int = 128_000

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens / 1000.0 * self.input_per_1k
            + completion_tokens / 1000.0 * self.output_per_1k
        )


DEFAULT_LADDER: tuple[ModelSpec, ...] = (
    ModelSpec("gpt-4o-mini", "openai", 0.00015, 0.0006, 1),
    ModelSpec("claude-haiku-4.5", "anthropic", 0.001, 0.005, 2),
    ModelSpec("gpt-4o", "openai", 0.0025, 0.01, 3),
    ModelSpec("claude-sonnet-4.5", "anthropic", 0.003, 0.015, 3),
)


@dataclass(slots=True)
class Route:
    model: ModelSpec
    reason: str
    estimated_usd: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model.name,
            "provider": self.model.provider,
            "strength": self.model.strength,
            "reason": self.reason,
            "estimated_usd": round(self.estimated_usd, 6),
        }


class ModelRouter:
    """Chooses the cheapest model that clears a task's required strength."""

    def __init__(
        self,
        budget: Any,
        ladder: tuple[ModelSpec, ...] = DEFAULT_LADDER,
        local_first: bool = False,
    ) -> None:
        self.budget = budget
        self.ladder = tuple(sorted(ladder, key=lambda m: (m.strength, m.output_per_1k)))
        self.local_first = local_first
        self.calls: list[dict[str, Any]] = []

    def providers_configured(self) -> dict[str, bool]:
        return {
            "openai": bool(os.environ.get("OPENAI_API_KEY")),
            "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
            "litellm": bool(os.environ.get("LITELLM_BASE_URL")),
            "local": bool(os.environ.get("OLLAMA_HOST") or os.environ.get("VLLM_BASE_URL")),
        }

    def route(
        self,
        strength: int = 1,
        prompt_tokens: int = 2_000,
        completion_tokens: int = 800,
    ) -> Route:
        strength = max(1, min(3, int(strength)))
        configured = self.providers_configured()
        candidates = [
            spec for spec in self.ladder
            if spec.strength >= strength and configured.get(spec.provider, False)
        ]
        if not candidates:
            # Nothing configured: still return the cheapest adequate plan so the UI can show
            # exactly which key is missing instead of inventing a working provider.
            fallback = next(
                (s for s in self.ladder if s.strength >= strength), self.ladder[-1]
            )
            return Route(
                model=fallback,
                reason=f"no provider credentials for strength {strength}; set "
                + ", ".join(f"{p.upper()}_API_KEY" for p in ("openai", "anthropic")),
                estimated_usd=fallback.cost(prompt_tokens, completion_tokens),
            )
        chosen = candidates[0]
        estimate = chosen.cost(prompt_tokens, completion_tokens)
        ok, detail = self.budget.check(estimate)
        if not ok:
            return Route(
                model=chosen,
                reason=f"{detail}; route downgraded to observe-only",
                estimated_usd=estimate,
            )
        return Route(
            model=chosen,
            reason=f"cheapest model at strength >= {strength} with credentials present",
            estimated_usd=estimate,
        )

    def record_call(
        self, model: str, prompt_tokens: int, completion_tokens: int, label: str
    ) -> dict[str, Any]:
        spec = next((s for s in self.ladder if s.name == model), None)
        if spec is None:
            return {"ok": False, "detail": f"unknown model {model!r}"}
        cost = spec.cost(prompt_tokens, completion_tokens)
        state = self.budget.record(cost, label, model=model)
        entry = {
            "ts": state.entries[-1]["ts"] if state.entries else 0.0,
            "model": model,
            "label": label,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "usd": round(cost, 6),
        }
        self.calls.append(entry)
        self.calls = self.calls[-500:]
        return {"ok": True, **entry, "budget": state.as_dict()}

    def snapshot(self) -> dict[str, Any]:
        return {
            "ladder": [
                {"model": s.name, "provider": s.provider, "strength": s.strength,
                 "input_per_1k": s.input_per_1k, "output_per_1k": s.output_per_1k}
                for s in self.ladder
            ],
            "providers": self.providers_configured(),
            "recent_calls": self.calls[-20:],
        }
