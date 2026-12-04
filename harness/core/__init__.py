"""Harness core: adapter contract, registry, event bus, supervision, audit."""

from .config import HarnessConfig, get_config
from .adapters import (
    AdapterResult,
    CircuitBreaker,
    CircuitOpenError,
    HealthState,
    IntegrationAdapter,
)
from .events import Event, EventBus
from .registry import RegisteredIntegration, Registry, load_registry
from .supervisor import AdapterSupervisor

__all__ = [
    "AdapterResult",
    "AdapterSupervisor",
    "CircuitBreaker",
    "CircuitOpenError",
    "Event",
    "EventBus",
    "HarnessConfig",
    "HealthState",
    "IntegrationAdapter",
    "RegisteredIntegration",
    "Registry",
    "get_config",
    "load_registry",
]
