"""Domain services package.

Submodules are loaded lazily (PEP 562) instead of eagerly importing every
service from this ``__init__``. ``from anvil.services import runs``,
``import anvil.services.runs`` and ``anvil.services.runs`` all keep working;
only the import happens on first use. This keeps ``import anvil.services``
cheap and avoids the eager package-wide dependency fan-out (v1.70 P2-3).
"""
from __future__ import annotations

import importlib

_MODULES = frozenset({
    "actions", "access_control", "agent_inbox", "artifact_gate", "artifact_sync",
    "background_jobs",
    "blocker_escalation", "board", "brief_session",
    "canonical_steps",
    "check_ledger", "child_handoff", "child_tasks", "clarification",
    "clarification_ledger", "compat",
    "context_blocks", "context_budget", "context_delivery", "context_engine",
    "context_explain",
    "context_fit_policy", "context_manifest", "context_packet",
    "context_router", "context_window_policy",
    "daemon",
    "daemon_common",
    "delegation_lineage", "delegation_requests", "deliverables",
    "delivery_queue", "dispatch", "dispatch_plan", "dispatch_policy", "dossier",
    "durable_recovery", "env_integrity",
    "evidence", "evidence_release", "eval_runner",
    "eval_suite", "experience_capture", "failure_attribution", "features",
    "finding_artifacts", "findings", "governance",
    "harvest", "history_retention", "hitl_metrics", "human_todo_sources", "human_todos",
    "human_wait", "inbox",
    "interrupt_policy",
    "issue_tracker",
    "knowledge",
    "knowledge_binding",
    "knowledge_card", "knowledge_card_store", "knowledge_clean",
    "knowledge_completion", "knowledge_harvest", "knowledge_quality",
    "knowledge_repos", "knowledge_stats", "leases", "ledger", "lock_set",
    "memory", "mention_intent", "mention_lifecycle", "mention_wake", "mentions",
    "metrics", "operations", "permissions",
    "planning",
    "planning_eval",
    "proposals",
    "readiness",
    "reconcile", "reminders", "replies", "replay", "repo_catalog", "repo_knowledge",
    "reviews", "rework", "role_eval", "role_evaluation", "role_evaluation_aggregation",
    "role_evaluation_planner", "role_evaluation_scope",
    "role_export", "role_space", "role_state",
    "role_generation", "roles", "rsi", "rsi_operators", "run_caps",
    "run_delivery", "runs", "runtime",
    "runtime_errors", "runtime_process", "runtime_proposals", "runtime_quota",
    "runtime_signals", "sandbox", "sandbox_worker", "slice_criteria",
    "slice_decisions", "slice_spec", "slice_verdicts", "slices", "starvation",
    "step_recovery",
    "stuck_tasks", "subagent_hint", "subagent_tracker", "task_knowledge", "task_readiness",
    "task_cleanup", "task_workspace", "tasks",
    "templates", "tokens", "tool_import", "tooling", "use_cases", "utility", "wake",
    "wait_catalog", "wake_context", "weights", "work_item_graph", "work_items", "workflow", "workflow_common",
    "workflow_definition", "workflow_execution", "workflow_review",
    "workflow_revision", "workflow_state", "workspace", "workspace_knowledge",
})

__all__ = sorted(_MODULES)


def __getattr__(name: str):
    if name in _MODULES:
        module = importlib.import_module(f".{name}", __name__)
        globals()[name] = module
        return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _MODULES)
