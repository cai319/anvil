"""Layer-0 snapshot of HumanTodo source ids for the db migration layer.

``anvil.services.human_todo_sources.SourceDef`` is the authority for a source's
shapes and ownership, but ``anvil.db`` (layer 0) may not import services
(layer 2). The S2 backfill needs two things that belong to the catalogue: the
canonical id set and the legacy provenance aliases. They live here so both the
catalogue and the db layer can read one copy. ``tests/test_human_todo_source_
contract.py`` fails when this snapshot drifts from the catalogue.

The shape fallback used to guess a source for provenance-less legacy rows.
Only shapes declared by exactly one source may backfill; a shared shape would
silently pick an arbitrary owner, so it is deliberately absent from
``UNIQUE_SHAPE_SOURCES`` and those rows stay NULL.
"""
from __future__ import annotations

#: Canonical source ids (mirrors the catalogue's ``SourceDef.id`` set).
SOURCE_IDS: frozenset[str] = frozenset({
    "acceptance",
    "action",
    "blocker_escalation",
    "board_draft",
    "child_handoff",
    "clarification",
    "closeout_repair",
    "context_fit_r4",
    "decision",
    "delegation",
    "finding",
    "finding_board",
    "gate",
    "lesson",
    "lesson_consolidation",
    "mention_delivery",
    "mention_reply",
    "notice",
    "poc_job",
    "proposal",
    "reconcile_self_heal",
    "rework_escalation",
    "rsi_candidate",
    "run_budget",
    "runtime_proposal",
    "sla_overdue",
    "slice_decision",
    "step_wake_budget",
    "task_review",
})

#: Pre-column provenance prefix -> canonical source id. The suffix after the
#: colon is state (step|task|l2|...), never part of the id.
PROVENANCE_ALIASES: dict[str, str] = {
    "rework_closure": "rework_escalation",
    "reconcile": "reconcile_self_heal",
    "hitl_metrics": "sla_overdue",
    "closeout": "closeout_repair",
}

#: ``(kind, object_type, action)`` -> source id, only where exactly one source
#: declares the shape. ``(l1_gate, workflow_step, review)``, ``(l1_gate, task,
#: review)`` and ``(l3_ops, task, repair)`` are shared and intentionally absent.
UNIQUE_SHAPE_SOURCES: dict[tuple[str, str, str], str] = {
    ("l1_gate", "decision_request", "answer"): "slice_decision",
    ("l1_gate", "workflow_step", "approve_acceptance"): "acceptance",
    ("l1_gate", "finding", "confirm"): "finding",
    ("l1_gate", "finding", "mark_false_positive"): "finding",
    ("l1_gate", "finding", "request_changes"): "finding",
    ("l1_gate", "finding_board", "confirm_board"): "finding_board",
    ("l1_gate", "board_draft", "approve"): "board_draft",
    ("l1_gate", "clarification", "confirm_brief"): "clarification",
    ("l1_gate", "clarification", "skip_brief"): "clarification",
    ("l1_gate", "lesson", "approve"): "lesson",
    ("l1_gate", "lesson_consolidation", "review"): "lesson_consolidation",
    ("l1_gate", "proposal", "approve"): "proposal",
    ("l1_gate", "action_card", "approve"): "action",
    ("l1_gate", "sandbox_job", "approve"): "poc_job",
    ("l1_gate", "rsi_candidate", "approve"): "rsi_candidate",
    ("l1_gate", "runtime_proposal", "transition"): "runtime_proposal",
    ("l2_request", "mention", "reply"): "mention_reply",
    ("l4_notice", "mention", "acknowledge_notice"): "notice",
    ("l2_request", "blocker", "escalate"): "blocker_escalation",
    ("l2_request", "workflow_step", "escalate"): "context_fit_r4",
    ("l3_ops", "blocker", "escalate"): "blocker_escalation",
    ("l1_gate", "workflow_step", "rework_escalation"): "rework_escalation",
    ("l1_gate", "task", "rework_escalation"): "rework_escalation",
    ("l3_ops", "mention_delivery", "repair"): "mention_delivery",
    ("l3_ops", "run", "repair"): "reconcile_self_heal",
    ("l3_ops", "run", "raise_budget"): "run_budget",
    ("l3_ops", "slice", "raise_budget"): "run_budget",
    ("l3_ops", "logical_step", "raise_budget"): "run_budget",
    ("l3_ops", "workflow", "repair"): "reconcile_self_heal",
    ("l4_notice", "task", "acknowledge_notice"): "sla_overdue",
}
