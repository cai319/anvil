"""Deterministic runtime-model scenario harness (#468)."""
from __future__ import annotations

from .clock import FakeClock
from .fakes import (
    FakeOrchestrator,
    FakeRoleExecutor,
    FakeRuntime,
    RoleAction,
)
from .faults import FaultInjector, InstrumentedConnection
from .harness import (
    DEFAULT_CLOCK,
    LOOP_STEP_ID,
    ScenarioHarness,
    loop_failure_definition,
    replay_loop_failure,
)

__all__ = [
    "DEFAULT_CLOCK",
    "LOOP_STEP_ID",
    "FakeClock",
    "FakeOrchestrator",
    "FakeRoleExecutor",
    "FakeRuntime",
    "FaultInjector",
    "InstrumentedConnection",
    "RoleAction",
    "ScenarioHarness",
    "loop_failure_definition",
    "replay_loop_failure",
]
