"""Shared remediation strategy naming, escalation levels and kind mapping.

Single owner for the strategy suffix convention used by the remediation
engine, its read model and retry triage:

* ``<base>_expanded`` -> L2 (expand upstream closure);
* ``<base>_backoff`` -> L3 (persisted capped backoff retries);
* ``<base>`` -> L1 (same-Slice target Attempt).
"""
from __future__ import annotations

STRATEGY_EVIDENCE = "evidence_remediation"
STRATEGY_CONTEXT = "context_remediation"
STRATEGY_MIXED = "mixed_remediation"

STRATEGY = STRATEGY_EVIDENCE
STRATEGY_EXPANDED = "evidence_remediation_expanded"
STRATEGY_BACKOFF = "evidence_remediation_backoff"

STRATEGY_LEVELS: dict[str, int] = {
    STRATEGY: 1, STRATEGY_EXPANDED: 2, STRATEGY_BACKOFF: 3,
}
STRATEGY_ORDER: tuple[str, ...] = (
    STRATEGY, STRATEGY_EXPANDED, STRATEGY_BACKOFF,
)
_SUFFIXES = ("_expanded", "_backoff")

KIND_EVIDENCE = "evidence"
KIND_CONTEXT = "context"
KIND_MIXED = "mixed"


def _strategy_name(strategy: str | None) -> str:
    return str(strategy or STRATEGY)


def strategy_level(strategy: str | None) -> int:
    """Escalation rung for a strategy name (defaults to L1)."""
    name = _strategy_name(strategy)
    if name in STRATEGY_LEVELS:
        return STRATEGY_LEVELS[name]
    if name.endswith("_backoff"):
        return 3
    if name.endswith("_expanded"):
        return 2
    return 1


def strategy_root(strategy: str | None) -> str:
    """Strategy name without the ``_expanded``/``_backoff`` escalation suffix."""
    root = _strategy_name(strategy)
    for suffix in _SUFFIXES:
        if root.endswith(suffix):
            return root[: -len(suffix)]
    return root


def strategy_for_level(level: int, *, base: str = STRATEGY) -> str:
    """Build the strategy name for an escalation level (L1/L2/L3)."""
    root = strategy_root(base)
    if level >= 3:
        return f"{root}_backoff"
    if level == 2:
        return f"{root}_expanded"
    return root


def next_strategy(strategy: str | None) -> tuple[str, int]:
    """Next escalation rung: L1 -> L2 expanded -> L3 backoff (stays L3)."""
    base = _strategy_name(strategy)
    level = strategy_level(base)
    if base in (STRATEGY, STRATEGY_EXPANDED, STRATEGY_BACKOFF):
        return STRATEGY_ORDER[min(level, 2)], min(level + 1, 3)
    if level >= 3:
        return base, 3
    return strategy_for_level(level + 1, base=base), min(level + 1, 3)


def remediation_kind(strategy: str | None) -> str:
    """Which remediation family a strategy name belongs to."""
    name = _strategy_name(strategy).lower()
    if name.startswith("mixed"):
        return KIND_MIXED
    if name.startswith("context"):
        return KIND_CONTEXT
    return KIND_EVIDENCE


__all__ = [
    "KIND_CONTEXT", "KIND_EVIDENCE", "KIND_MIXED",
    "STRATEGY", "STRATEGY_BACKOFF", "STRATEGY_CONTEXT", "STRATEGY_EVIDENCE",
    "STRATEGY_EXPANDED", "STRATEGY_LEVELS", "STRATEGY_MIXED", "STRATEGY_ORDER",
    "next_strategy", "remediation_kind", "strategy_for_level",
    "strategy_level", "strategy_root",
]
