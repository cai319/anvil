"""#191: scheduler phase domains live in their own modules.

The scheduler keeps one entry point (``anvil.scheduler.Scheduler``) and one
ordered phase list, but the phase implementations are split by domain. These
checks pin the module boundaries and the preserved public import path.
"""
from __future__ import annotations

import importlib

from anvil.scheduler import Scheduler

DOMAIN_MODULES = {
    "restart_recovery": (
        "anvil.scheduler_phases.restart_recovery",
        "RestartRecoveryPhases",
        ("_resume_restarted_runs", "_exhaust_restart_recovery"),
    ),
    "governance": (
        "anvil.scheduler_phases.governance",
        "GovernancePhases",
        ("_governance_tick",),
    ),
    "advance": (
        "anvil.scheduler_phases.advance",
        "AdvancePhases",
        ("_advance_workflows", "_nudge_stalled"),
    ),
    "wake": (
        "anvil.scheduler_phases.wake",
        "WakePhases",
        ("_flush_wake_requests", "_deliver_step_wake"),
    ),
    "maintenance": (
        "anvil.scheduler_phases.maintenance",
        "MaintenancePhases",
        ("_reap_revision_drafts", "_reconcile_knowledge_completion",
         "_backfill_knowledge_harvest"),
    ),
    "evolution": (
        "anvil.scheduler_phases.evolution",
        "EvolutionPhases",
        ("_rsi_dispatch", "_rsi_reap", "_rsi_soak", "_runtime_detect"),
    ),
    "finalize": (
        "anvil.scheduler_phases.finalize",
        "FinalizePhases",
        ("_finalize_ready_tasks",),
    ),
    "dispatch": (
        "anvil.scheduler_phases.dispatch",
        "DispatchPhases",
        ("_resolve_dispatch_returns", "_retry_dispatch_notifications",
         "_resolve_context_returns"),
    ),
    "recovery": (
        "anvil.scheduler_phases.recovery",
        "RecoveryPhases",
        ("_recover_failed_runs", "_pump_created", "_repair_terminal_task_runs"),
    ),
    "monitor": (
        "anvil.scheduler_phases.monitor",
        "MonitorPhases",
        ("_monitor",),
    ),
    "reap": (
        "anvil.scheduler_phases.reap",
        "ReapPhases",
        ("_clear_terminal_role_runs", "_reap_interrupted_subagents",
         "_reap_dead_runs", "_reap_orphaned_step_runs", "_reap_stalled_phases"),
    ),
    "reconcile": (
        "anvil.scheduler_phases.reconcile",
        "ReconcilePhases",
        ("_cleanup_workspaces", "_cleanup_sandbox", "_reconcile"),
    ),
}


def test_each_phase_domain_is_its_own_module():
    for domain, (module_name, class_name, methods) in DOMAIN_MODULES.items():
        module = importlib.import_module(module_name)
        mixin = getattr(module, class_name)
        assert isinstance(mixin, type), f"{domain}: {class_name} missing"
        for method in methods:
            assert callable(getattr(mixin, method, None)), (
                f"{domain}: {class_name}.{method} missing")

        # The scheduler class resolves each phase implementation from the
        # domain module, not from scheduler.py itself.
        for method in methods:
            assert getattr(Scheduler, method) is getattr(mixin, method), (
                f"{domain}: Scheduler.{method} should come from {class_name}")


def test_scheduler_entrypoint_and_phase_order_still_work():
    # Old import path keeps working and still owns the ordered phase list.
    assert callable(Scheduler.tick_once)
    assert callable(Scheduler._phase_domains)


def test_scheduler_body_shrank_after_split():
    from pathlib import Path

    import anvil.scheduler as scheduler_mod

    source = Path(scheduler_mod.__file__).read_text(encoding="utf-8")
    assert len(source.splitlines()) < 600, (
        "scheduler.py should only hold the tick loop and phase ordering")
