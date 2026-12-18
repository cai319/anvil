"""Compatibility facade over the single Wait Catalog (#477).

The canonical implementation lives in :mod:`services.wait_catalog`. This module
keeps the historical ``human_wait`` import surface (signal catalogue, WaitFacts
and the shared human-wait predicates) so existing callers and tests stay on the
same single derivation instead of a second heuristic.
"""
from __future__ import annotations

from . import wait_catalog as _wait_catalog
from .wait_catalog import (  # noqa: F401
    ALL_SIGNALS,
    NOT_WAITING,
    NOT_WAITING_FACT,
    REASON_ACCEPTANCE,
    REASON_CLARIFICATION,
    REASON_DECISION,
    REASON_FINDINGS,
    REASON_GATE,
    REASON_MENTION,
    REASON_PLAN_DRAFT,
    REASON_REVIEW,
    REASON_SLICE_DECISION,
    RECONCILE_SIGNALS,
    SIGNAL_ACCEPTANCE,
    SIGNAL_CLARIFICATION,
    SIGNAL_DELEGATION,
    SIGNAL_DECISION_PACKET,
    SIGNAL_FINDINGS,
    SIGNAL_GATE,
    SIGNAL_LEGACY_MENTION,
    SIGNAL_PLAN_DRAFT,
    SIGNAL_REWORK_ESCALATION,
    SIGNAL_SLICE_DECISION,
    SIGNAL_SUSPENDED,
    SIGNAL_TASK_REVIEW,
    SIGNALS,
    WAIT_REASONS,
    HumanWait,
    SignalDef,
    SignalEvidence,
    WaitFact,
    _PRECEDENCE,
    _WaitEvidence,
    _as_dict,
    _collect_wait_evidence,
    _evaluate,
    _fact_from_evidence,
    _known_step_ids,
    _placeholders,
    _selected_signals,
    _signal_since,
    _task_active,
    _task_active_by_id,
    _workflow_row,
    attach_awaiting_human,
    attach_wait_facts,
    completed_boards_with_submitted_findings,
    evaluate_task_signals,
    evaluate_workflow_signals,
    latest_workflow,
    legacy_mention_wait_for_runs,
    pending_acceptance_packets,
    pending_decision_packets,
    pending_slice_decision_ids,
    pending_slice_decisions,
    run_wait_fact,
    step_wait_facts,
    submitted_gate_steps,
    suspended_waiting_human_ids,
    task_awaiting_human,
    task_awaiting_human_batch,
    workflow_awaiting_human,
    workflow_wait_fact,
)


def __getattr__(name: str):
    """Delegate any remaining historical attribute to the Wait Catalog."""
    try:
        return getattr(_wait_catalog, name)
    except AttributeError as exc:  # pragma: no cover - defensive
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}") from exc
