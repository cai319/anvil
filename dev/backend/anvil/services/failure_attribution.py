"""Deterministic failure attribution (REE-FACTS-2).

One question for scoring, role performance and RSI evidence: was this failure
the role's own doing?

``attribute`` maps run/step failure evidence onto exactly one of
``infrastructure | harness | role | unknown``. The mapping is a fixed table,
never inferred from free text, so equal evidence always yields equal output.

Rules:
- Infrastructure and harness evidence never count against a role.
- ``system_restart`` wins over an ``agent_exit_*`` class (ADR-0007: a backend
  restart is not an agent failure).
- Missing or unrecognised evidence is ``unknown``, never ``role``: a role is
  only blamed when the engine recorded an agent-class failure.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .failure_taxonomy import PROVIDER_LIMIT_FAILURE_CLASSES

INFRASTRUCTURE = "infrastructure"
HARNESS = "harness"
ROLE = "role"
UNKNOWN = "unknown"

#: Platform/provider/lease/restart evidence; never consumes a role failure.
#: The platform names mirror ``blocker_escalation.PLATFORM_FAILURE_CLASSES``;
#: provider limits are shared with ``failure_taxonomy`` (no parallel taxonomy).
INFRASTRUCTURE_FAILURE_CLASSES = frozenset({
    "system_restart",
    "lease_expired",
    "network_outage",
    "platform_env",
    "platform_timeout",
    "runtime_env_error",
    "spawn_error",
    "environment",
}) | PROVIDER_LIMIT_FAILURE_CLASSES

#: The evaluation harness itself failed; not the role.
HARNESS_FAILURE_CLASSES = frozenset({"harness_error"})

#: Explicit agent-failure classes.
ROLE_FAILURE_CLASSES = frozenset({"agent_error"})

#: Generic agent process exits (``classify_failure`` fallback).
_ROLE_FAILURE_PREFIX = "agent_exit_"


def _normalized(value: Any) -> str:
    return str(value).strip().lower() if value is not None else ""


def attribute(failure_class: Any = None, *,
              suspend_kind: Any = None) -> str:
    """Return ``infrastructure``, ``harness``, ``role`` or ``unknown``.

    Both arguments are untrusted stored evidence; they are only compared
    against fixed tables after case/whitespace normalization.
    """
    failure_class = _normalized(failure_class)
    suspend_kind = _normalized(suspend_kind)
    evidence = (failure_class, suspend_kind)
    if any(value in INFRASTRUCTURE_FAILURE_CLASSES for value in evidence):
        return INFRASTRUCTURE
    if any(value in HARNESS_FAILURE_CLASSES for value in evidence):
        return HARNESS
    if (failure_class in ROLE_FAILURE_CLASSES
            or failure_class.startswith(_ROLE_FAILURE_PREFIX)):
        return ROLE
    return UNKNOWN


def is_role_failure(failure_class: Any = None, *,
                    suspend_kind: Any = None) -> bool:
    """Whether the failure belongs in a role's own failure denominator."""
    return attribute(failure_class, suspend_kind=suspend_kind) == ROLE


def attribute_run(run: Mapping[str, Any] | None) -> str:
    """Attribution for a ``runs`` row (or any mapping with the same columns)."""
    if not isinstance(run, Mapping):
        return UNKNOWN
    return attribute(run.get("failure_class"),
                     suspend_kind=run.get("suspend_kind"))


__all__ = [
    "HARNESS",
    "HARNESS_FAILURE_CLASSES",
    "INFRASTRUCTURE",
    "INFRASTRUCTURE_FAILURE_CLASSES",
    "ROLE",
    "ROLE_FAILURE_CLASSES",
    "UNKNOWN",
    "attribute",
    "attribute_run",
    "is_role_failure",
]
