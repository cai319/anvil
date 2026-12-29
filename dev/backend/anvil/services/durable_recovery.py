"""Generic failed-Slice recovery seam (#469).

Owns the P0 failure lifecycle for workflow Slice rows:

* classify a failed Slice's ``failure_class`` (retryable vs terminal);
* schedule an automatic retry with exponential backoff, a cold session for
  technical failures and a bounded failure note (#368 semantics);
* when the recovery budget is exhausted (or the class is non-retryable),
  aggregate one actionable ``HumanTodo`` per Cycle/Loop group with the four
  options — retry this Slice, retry the whole Cycle, explicitly skip, or
  @Cindy revise — and clean up pending Slices in the failure closure;
* reopen the cleaned closure / close the escalation when a human retries or
  explicitly skips the failed Slice.

Scheduler helpers leave the transaction to their caller. Human recovery
commands commit their action, including any associated outbox delivery.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

from .. import config
from ..util import jloads, now_iso, now_utc, parse_utc
from . import (
    attempt_cleanup, canonical_steps, failure_taxonomy, human_todos, ledger, readiness,
    step_failure, step_recovery, workflow_state,
)
from .failure_taxonomy import (
    CONTEXT_INPUT_FAILURE_CLASSES, NON_RETRYABLE_FAILURE_CLASSES,
    PROVIDER_LIMIT_FAILURE_CLASSES,
)

AUDIT_ESCALATED = "step.recovery_escalated"
ESCALATION_TITLE_PREFIX = "步骤"
UPSTREAM_FAILED = "upstream_failed"

OPTION_RETRY_SLICE = "retry_slice"
OPTION_RETRY_CYCLE = "retry_cycle"
OPTION_SKIP_SLICE = "skip_slice"
OPTION_REVISE_WITH_CINDY = "revise_with_cindy"

OPTION_LABELS: dict[str, str] = {
    OPTION_RETRY_SLICE: "重试该 Slice",
    OPTION_RETRY_CYCLE: "重试整 Cycle",
    OPTION_SKIP_SLICE: "显式跳过",
    OPTION_REVISE_WITH_CINDY: "@Cindy 修订",
}
OPTION_ORDER: tuple[str, ...] = (
    OPTION_RETRY_SLICE, OPTION_RETRY_CYCLE, OPTION_SKIP_SLICE,
    OPTION_REVISE_WITH_CINDY,
)

# ---- unified recovery policy ----------------------------------------------

CATEGORY_PROVIDER = "provider"
CATEGORY_CONTEXT_FIT = "context_fit"
CATEGORY_RESTART = "restart"
CATEGORY_BUDGET = "budget"
CATEGORY_SEMANTIC = "semantic"
CATEGORY_TECHNICAL = "technical"
CATEGORY_INFRASTRUCTURE = "infrastructure"

#: Transient infrastructure/outage classes: retryable, bounded by the normal
#: attempt budget, but exempt from the step wake budget (like restarts). A
#: host sleep or DNS/connectivity outage must not turn into terminal
#: ``step_wake_budget_exhausted`` before connectivity can return.
TRANSIENT_INFRASTRUCTURE_FAILURE_CLASSES = frozenset({
    "lease_expired",
    failure_taxonomy.FAILURE_NETWORK_OUTAGE,
    "platform_env",
    "platform_timeout",
    "runtime_env_error",
    "spawn_error",
    "environment",
})

CONTEXT_FIT_FAILURE_CLASSES = frozenset({
    "context_overflow",
    "context_rotation_loop",
    "context_fit",
    "context_fit_exhausted",
    "context_payload_overflow",
})

#: Semantic stops: the same attempt would fail for the same reason and a human
#: (or a new Workflow revision) owns the next move. Never auto-retried.
SEMANTIC_FAILURE_CLASSES = frozenset({
    "human_rejected", "human_rework", "rework", "rejected",
    "cancelled", "canceled", "out_of_scope", "abandoned_by_user",
    "role_unavailable", "rework_escalated", "rework_exhausted",
    "clarification", "waiting_human", "spec_error", "contract_violation",
    "permission_denied", "governance_denied", "workflow_terminated",
    "terminated", "plan_error", "planning_rejected", "plan_rejected",
    "validation_failed", "verification_failed", "acceptance_rejected",
    "gate_blocked", "manual_stop",
}) | CONTEXT_INPUT_FAILURE_CLASSES


@dataclass(frozen=True)
class RecoveryPolicy:
    """Single classification table for every Step/Slice failure class.

    Category-specific parameters (provider cool-down, restart budget exemption,
    context-fit cold retry) live here; callers only consult this table instead
    of branching on provider-only classes.
    """

    failure_class: str
    category: str
    retryable: bool
    consume_budget: bool
    cold_session: bool
    delay_seconds: float
    reason: str
    wake_budget_exempt: bool = False


def failure_category(failure_class: str | None,
                     suspend_kind: str | None = None) -> str:
    fc = str(failure_class or "").strip()
    sk = str(suspend_kind or "").strip()
    if fc in (attempt_cleanup.UNCONFIRMED, "wake_delivery_exhausted"):
        return CATEGORY_SEMANTIC
    if sk == "system_restart" or fc in ("system_restart", "restart"):
        return CATEGORY_RESTART
    if fc in TRANSIENT_INFRASTRUCTURE_FAILURE_CLASSES:
        return CATEGORY_INFRASTRUCTURE
    if fc in NON_RETRYABLE_FAILURE_CLASSES or "budget" in fc:
        return CATEGORY_BUDGET
    if (fc in SEMANTIC_FAILURE_CLASSES
            or fc.startswith("semantic")
            or fc.startswith("human_")):
        return CATEGORY_SEMANTIC
    if (fc in PROVIDER_LIMIT_FAILURE_CLASSES
            or fc in ("provider_limit", "provider_error")):
        return CATEGORY_PROVIDER
    if (fc in CONTEXT_FIT_FAILURE_CLASSES
            or "context_overflow" in fc
            or "context_rotation" in fc
            or fc in ("context-fit", "context_fit")):
        return CATEGORY_CONTEXT_FIT
    return CATEGORY_TECHNICAL


def _provider_delay(attempt: int) -> float:
    configured = float(getattr(config, "PROVIDER_STEP_AUTO_RETRY_SECONDS", 0.0)
                       or 0.0)
    if configured > 0:
        return configured
    cooldown = float(getattr(config, "DISPATCH_QUOTA_COOLDOWN_SECONDS", 0.0)
                     or 0.0)
    if bool(getattr(config, "PROVIDER_STEP_AUTO_RETRY_ENABLED", True)):
        return max(0.0, cooldown)
    return retry_backoff_seconds(attempt)


def recovery_policy(failure_class: str | None, *,
                    suspend_kind: str | None = None,
                    attempt: int = 1) -> RecoveryPolicy:
    """Classify one failure into the unified recovery table.

    ``attempt`` is the 1-based attempt that would be scheduled; it only feeds
    the exponential backoff. Budget caps are enforced by the scheduling
    functions because they depend on ``consume_budget``.
    """
    fc = str(failure_class or "").strip()
    attempt = max(1, int(attempt or 1))
    category = failure_category(fc, suspend_kind)
    if category == CATEGORY_RESTART:
        return RecoveryPolicy(
            failure_class=fc, category=category, retryable=True,
            consume_budget=False, cold_session=False,
            delay_seconds=retry_backoff_seconds(attempt),
            reason="system_restart_is_not_agent_failure",
            wake_budget_exempt=True)
    if category == CATEGORY_INFRASTRUCTURE:
        return RecoveryPolicy(
            failure_class=fc, category=category, retryable=True,
            consume_budget=True, cold_session=True,
            delay_seconds=retry_backoff_seconds(attempt),
            reason="transient_infrastructure_backoff",
            wake_budget_exempt=True)
    if category == CATEGORY_BUDGET:
        return RecoveryPolicy(
            failure_class=fc, category=category, retryable=False,
            consume_budget=True, cold_session=False, delay_seconds=0.0,
            reason="budget_exhausted_waits_for_human")
    if category == CATEGORY_SEMANTIC:
        return RecoveryPolicy(
            failure_class=fc, category=category, retryable=False,
            consume_budget=False, cold_session=False, delay_seconds=0.0,
            reason="semantic_stop_waits_for_human_or_revision")
    if category == CATEGORY_PROVIDER:
        return RecoveryPolicy(
            failure_class=fc, category=category, retryable=True,
            consume_budget=True, cold_session=True,
            delay_seconds=_provider_delay(attempt),
            reason="provider_limit_cool_down")
    if category == CATEGORY_CONTEXT_FIT:
        return RecoveryPolicy(
            failure_class=fc, category=category, retryable=True,
            consume_budget=True, cold_session=True,
            delay_seconds=retry_backoff_seconds(attempt),
            reason="context_fit_cold_retry")
    return RecoveryPolicy(
        failure_class=fc, category=category, retryable=True,
        consume_budget=True, cold_session=True,
        delay_seconds=retry_backoff_seconds(attempt),
        reason="technical_failure_backoff")


def classifier_metadata(failure_class: str | None) -> dict:
    """Small serializable view of the policy used in events/read models."""
    policy = recovery_policy(failure_class)
    return {
        "failure_class": policy.failure_class,
        "category": policy.category,
        "retryable": policy.retryable,
        "consume_budget": policy.consume_budget,
        "cold_session": policy.cold_session,
        "wake_budget_exempt": policy.wake_budget_exempt,
        "reason": policy.reason,
    }


# ---- classification / schedule --------------------------------------------


def retry_backoff_seconds(attempt: int) -> float:
    base = max(1.0, float(config.AUTO_RECOVER_BACKOFF_SECONDS))
    cap = max(base, float(config.AUTO_RECOVER_MAX_BACKOFF_SECONDS))
    return min(cap, base * (2 ** max(0, int(attempt) - 1)))


def is_retryable_class(failure_class: str | None, *,
                       suspend_kind: str | None = None) -> bool:
    return recovery_policy(
        failure_class, suspend_kind=suspend_kind).retryable


def max_recovery_attempts() -> int:
    try:
        return max(1, int(config.AUTO_RECOVER_MAX_ATTEMPTS))
    except (TypeError, ValueError):
        return 1


def _now_dt(now: str | None) -> datetime:
    if now:
        parsed = parse_utc(now)
        if parsed is not None:
            return parsed
    return now_utc()


def _now_iso(now: str | None) -> str:
    return now or now_iso()


# ---- escalation grouping ---------------------------------------------------


def escalation_group(wf: dict, step: dict) -> dict:
    """Resolve the aggregation boundary for one failed Slice.

    Loop Slices aggregate per ``(Loop, Cycle)`` so every failed Slice in the
    same Cycle updates one card; flat steps keep their existing per-step key
    (``workflow_id:step_id``) so single-step escalation cards are unchanged.
    """
    wid = str(wf["id"])
    step_id = str(step.get("step_id") or "")
    loop_id = str(step.get("loop_id") or step.get("loop_header_id")
                  or "").strip()
    cycle_key = str(step.get("cycle_key") or "").strip()
    if (str(step.get("slice_kind") or "") in ("loop_body", "loop_slice")
            and loop_id and cycle_key):
        return {
            "group_type": "cycle",
            "object_id": f"{wid}:cycle:{loop_id}:{cycle_key}",
            "step_id": step_id,
            "loop_id": loop_id,
            "cycle_key": cycle_key,
        }
    return {
        "group_type": "slice",
        "object_id": f"{wid}:{step_id}",
        "step_id": step_id,
        "loop_id": loop_id or None,
        "cycle_key": cycle_key or None,
    }


def _group_rows(conn: sqlite3.Connection, workflow_id: str,
                group: dict) -> list[dict]:
    if group["group_type"] == "cycle":
        rows = canonical_steps.load_step_rows(conn, workflow_id)
        return [
            row for row in rows
            if str(row.get("loop_id") or "") == str(group.get("loop_id") or "")
            and str(row.get("cycle_key") or "") == str(group.get("cycle_key") or "")
            and str(row.get("slice_kind") or "plain") != "loop_header"
        ]
    row = canonical_steps.get_step_row(
        conn, workflow_id, str(group.get("step_id") or ""))
    return [row] if row is not None else []


def _failed_rows(conn: sqlite3.Connection, workflow_id: str,
                 group: dict) -> list[dict]:
    return [
        row for row in _group_rows(conn, workflow_id, group)
        if str(row.get("status") or "") in readiness.FAILED_STATUSES
    ]


def _group_has_failed(conn: sqlite3.Connection, workflow_id: str,
                      group: dict) -> bool:
    return bool(_failed_rows(conn, workflow_id, group))


def _workflow_units(conn: sqlite3.Connection, workflow_id: str) -> list[dict]:
    return readiness.load_step_units(conn, workflow_id)


def _closure_pending(conn: sqlite3.Connection, workflow_id: str,
                     failed_ids: list[str]) -> list[str]:
    units = _workflow_units(conn, workflow_id)
    by_id = {str(unit["id"]): unit for unit in units}
    order = readiness.load_cycle_order(conn, workflow_id)
    descendants = readiness.downstream_ids(
        units, failed_ids, cycle_order=order, include_lane=False)
    return [
        sid for sid in descendants
        if str((by_id.get(sid) or {}).get("status") or "") == "pending"
    ]


# ---- notes / cold session --------------------------------------------------


def _latest_run(conn: sqlite3.Connection, workflow_id: str,
                step_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM runs WHERE workflow_id=? AND step_id=? "
        "ORDER BY COALESCE(ended_at, started_at, '') DESC, rowid DESC LIMIT 1",
        (workflow_id, step_id)).fetchone()
    return dict(row) if row is not None else None


def _failure_note(conn: sqlite3.Connection, step: dict, run_row: dict | None,
                  failure_class: str) -> str:
    from . import runs as runs_service

    row = run_row or {}
    log_tail = ""
    try:
        log_tail = runs_service.read_log_tail_text(
            row.get("log_path"), limit=8000).strip()
    except Exception:  # noqa: BLE001 — evidence missing never blocks recovery
        log_tail = ""
    error_tail = "\n".join(
        part for part in (str(row.get("failure_message") or "").strip(),
                          log_tail) if part)
    files = [str(path) for path in (step.get("scope_paths") or [])
             if str(path).strip()]
    return failure_taxonomy.format_failure_note(
        failure_class=failure_class,
        last_action="",
        error_tail=error_tail,
        files=files,
        attempted_fixes=(
            f"自动恢复 {int(step.get('recovery_count') or 0)} 次；"
            f"返工 {int(step.get('rework_count') or 0)} 次"))


def clear_slice_session(conn: sqlite3.Connection, wf: dict, step: dict,
                        note: str, *, daemon=None) -> None:
    """Drop only this Slice's session in the retry transaction, then evict its cache."""
    from . import daemon as daemon_service
    from . import daemon_common

    role = str(step.get("role_slug") or "")
    task_id = str(wf.get("task_id") or "")
    step_id = str(step.get("step_id") or "") or None
    stage = step.get("stage")
    mgr = daemon
    if mgr is None:
        try:
            mgr = daemon_service.get_manager()
        except Exception:  # noqa: BLE001 — still clear the persisted slot
            mgr = None
    key = daemon_common.context_key(
        task_id, step.get("cycle_key"), stage=stage, slice_id=step_id)
    daemon_common.clear_session(
        conn, role, note, task_key_value=key, task_id=task_id,
        slice_id=step_id, stage=stage, commit=False)
    if mgr is not None:
        try:
            invalidate = getattr(mgr, "invalidate_slice_memory", None)
            if callable(invalidate):
                invalidate(role, key)
            else:
                mgr.mark_needs_fresh_context(
                    role, note, task_id=task_id, slice_id=step_id, stage=stage)
        except Exception:  # noqa: BLE001 — in-memory clear is best effort
            pass


# ---- terminal failure: escalation + cleanup --------------------------------


def _options_payload(step_id: str, group: dict) -> list[dict]:
    options: list[dict] = []
    for option_id in OPTION_ORDER:
        item: dict = {"id": option_id, "label": OPTION_LABELS[option_id]}
        if option_id in (OPTION_RETRY_SLICE, OPTION_SKIP_SLICE):
            item["step_id"] = step_id
        elif option_id == OPTION_RETRY_CYCLE:
            item["cycle_key"] = group.get("cycle_key")
            item["loop_id"] = group.get("loop_id")
        elif option_id == OPTION_REVISE_WITH_CINDY:
            item["target"] = "cindy"
        options.append(item)
    return options


def _sibling_context(rows: list[dict], primary_step_id: str) -> dict:
    failed = []
    for row in rows:
        if str(row.get("status") or "") not in readiness.FAILED_STATUSES:
            continue
        failed.append({
            "step_id": str(row.get("step_id") or ""),
            "slice_id": str(row.get("step_id") or ""),
            "title": str(row.get("title") or ""),
            "role_slug": str(row.get("role_slug") or ""),
            "cycle_key": row.get("cycle_key"),
            "logical_step_id": row.get("body_step_id"),
            "failure_class": row.get("failure_reason"),
            "failure_reason": row.get("failure_reason"),
            "recovery_count": int(row.get("recovery_count") or 0),
        })
    failed.sort(key=lambda item: (item["step_id"] != primary_step_id,
                                  item["step_id"]))
    return {
        "failed_slices": failed,
        "failed_slice_ids": [item["step_id"] for item in failed],
    }


def _failure_stamp(rows: list[dict]) -> dict:
    # A fresh attempt must reopen a card even if the same Slice fails again.
    return {str(r["step_id"]): [r.get("run_id"), r.get("ended_at"),
                                r.get("failure_reason"), r.get("rework_count"),
                                r.get("recovery_count")] for r in rows}


def record_terminal_failure(
    conn: sqlite3.Connection, wf: dict, step: dict, *,
    reason: str = "",
    failure_class: str | None = None,
    now: str | None = None,
    daemon=None,
) -> dict:
    """Aggregate one escalation for a terminal failure and clean its closure."""
    wid = str(wf["id"])
    step_id = str(step["step_id"])
    stamp = _now_iso(now)
    group = escalation_group(wf, step)
    rows = _group_rows(conn, wid, group)
    failed_rows = [row for row in rows if row.get("status") in readiness.FAILED_STATUSES]
    if not failed_rows:
        failed_rows = [dict(step)]
    failed_ids = [str(row["step_id"]) for row in failed_rows]
    failed_ids = list(dict.fromkeys([step_id, *failed_ids]))
    existing = human_todos.get(
        conn, ("workflow_step", group["object_id"], step_failure.TODO_ACTION))
    previous = (
        existing.context if existing is not None
        and isinstance(existing.context, dict) else {})
    owner = step_failure.TODO_SOURCE
    specialized = (
        existing is not None
        and existing.state.value == "open"
        and str(existing.source or "") not in ("", owner)
    )
    awaiting_revision = (
        existing is not None and existing.source == owner
        and existing.state is human_todos.HumanTodoState.RESOLVED
        and previous.get("revision_failures") == _failure_stamp(failed_rows))
    missing_inputs = (str(failure_class or step.get("failure_reason") or "")
                      == failure_taxonomy.FAILURE_CONTEXT_INPUT_MISSING)
    # Missing inputs have no generic card. Terminal cards cannot reopen.
    # In either case, use the durable receipt for this exact failure instead.
    already_reported = False
    if missing_inputs or (existing and existing.state in (
            human_todos.HumanTodoState.EXPIRED, human_todos.HumanTodoState.SUPERSEDED)):
        receipt = conn.execute(
            "SELECT payload_json FROM audit WHERE task_id=? AND action=? "
            "AND json_valid(payload_json) AND json_extract(payload_json, '$.object_id')=? "
            "ORDER BY id DESC LIMIT 1",
            (wf.get("task_id"), AUDIT_ESCALATED, group["object_id"])).fetchone()
        already_reported = bool(receipt and jloads(receipt[0], {}).get(
            "failure_stamp") == _failure_stamp(failed_rows))
    if (specialized or awaiting_revision or already_reported
            or (existing is not None
                and existing.state.value == "open"
                and previous.get("recovery_aggregate")
                and sorted(previous.get("failed_slice_ids") or []) == sorted(failed_ids)
                and str(previous.get("loop_id") or "") == str(group.get("loop_id") or "")
                and str(previous.get("cycle_key") or "") == str(group.get("cycle_key") or ""))):
        return {
            "object_id": group["object_id"],
            "group_type": group["group_type"],
            "failed_slices": failed_ids,
            "skipped": [],
            "pending_closure": previous.get("affected_slices") or [],
            "deduped": True,
        }
    pending_closure = _closure_pending(conn, wid, failed_ids)

    runtime_id = previous.get("runtime_id")
    if runtime_id is None:
        try:
            from . import runtime_quota
            runtime_id = runtime_quota.runtime_of_role(
                conn, step.get("role_slug"))
        except Exception:  # noqa: BLE001 — optional context only
            runtime_id = None
    context = _sibling_context(
        rows if rows else [dict(step)], step_id)
    context.update({
        "recovery_aggregate": True,
        "revision_failures": None,
        "group_type": group["group_type"],
        "group_id": group["object_id"],
        "loop_id": group.get("loop_id"),
        "cycle_key": group.get("cycle_key"),
        "logical_step_id": step.get("body_step_id"),
        "runtime_id": runtime_id,
        "options": list(OPTION_ORDER),
        "option_labels": dict(OPTION_LABELS),
        "options_detail": _options_payload(step_id, group),
        "retry_targets": {
            "slice": step_id,
            "cycle": failed_ids,
        },
        "affected_slices": pending_closure,
    })
    if group["group_type"] == "cycle":
        title = (
            f"Cycle {group['cycle_key']} 失败（{len(failed_ids)} 个 Slice）："
            f"{step.get('title') or step_id}")
        expected = (
            "选择一个恢复动作：重试该 Slice（retry_slice）、重试整 Cycle"
            "（retry_cycle）、显式跳过（skip_slice）或 @Cindy 修订"
            "（revise_with_cindy）；已通过的 Slice 不会重跑")
    else:
        title = None
        expected = None
    if (failure_class or step.get("failure_reason")) == attempt_cleanup.UNCONFIRMED:
        expected = attempt_cleanup.REVIEW
    if not specialized and not missing_inputs:
        step_failure.escalate_group(
            conn, workflow_id=wid, object_id=group["object_id"],
            task_id=wf.get("task_id"), step_id=step_id,
            role_slug=step.get("role_slug"), reason=reason,
            failure_class=failure_class or step.get("failure_reason"),
            title=title, expected_action=expected, context=context,
            now=stamp)
    skipped = cleanup_failed_closure(
        conn, wf, failed_ids, now=stamp)
    payload = {
        "object_id": group["object_id"],
        "workflow_id": wid,
        "step_id": step_id,
        "group_type": group["group_type"],
        "loop_id": group.get("loop_id"),
        "cycle_key": group.get("cycle_key"),
        "failed_slices": failed_ids,
        "affected_slices": pending_closure,
        "skipped_slices": skipped,
        "options": list(OPTION_ORDER),
        "failure_class": failure_class or step.get("failure_reason"),
    }
    payload["failure_stamp"] = _failure_stamp(failed_rows)
    ledger.emit_audit(
        conn, role_slug=None, task_id=wf.get("task_id"),
        action=AUDIT_ESCALATED, payload=payload, now=stamp)
    return {
        "object_id": group["object_id"],
        "group_type": group["group_type"],
        "failed_slices": failed_ids,
        "skipped": skipped,
        "pending_closure": pending_closure,
        "deduped": False,
    }


def cleanup_failed_closure(
    conn: sqlite3.Connection, wf: dict, failed_ids: list[str], *,
    now: str | None = None,
) -> list[str]:
    """Mark pending Slices in the failure closure ``skipped``.

    The terminal failed Slice stays ``failed`` (so the Loop/Cycle aggregate is
    failed, never done); only genuinely unreachable pending descendants are
    closed. Same-Lane predecessor edges are scheduling barriers, so later
    Cycles queued behind a failed Lane stay pending/recoverable instead of
    being permanently auto-skipped as ``upstream_failed``.
    """
    wid = str(wf["id"])
    stamp = _now_iso(now)
    units = _workflow_units(conn, wid)
    by_id = {str(unit["id"]): unit for unit in units}
    order = readiness.load_cycle_order(conn, wid)
    descendants = readiness.downstream_ids(
        units, failed_ids, cycle_order=order, include_lane=False)
    skipped: list[str] = []
    label = ", ".join(failed_ids[:2])
    for sid in descendants:
        unit = by_id.get(sid)
        if unit is None or unit.get("status") != "pending":
            continue
        if str(unit.get("slice_kind") or "") == "loop_header":
            continue
        if workflow_state.transition_step(
                conn, wid, sid, "skipped", from_statuses=("pending",),
                fields={
                    "failure_reason": UPSTREAM_FAILED,
                    "summary": f"自动跳过：上游失败闭包（{label}）",
                    "next_retry_at": None, "lease_id": None,
                    "fence_token": 0, "ended_at": stamp,
                }, now=stamp):
            skipped.append(sid)
    return skipped


# ---- retry / reopen --------------------------------------------------------


def schedule_automatic_retry(
    conn: sqlite3.Connection, wf: dict, step: dict, *,
    failure_class: str | None = None,
    now: str | None = None,
    daemon=None,
    suspend_kind: str | None = None,
) -> bool:
    """Schedule one automatic retry for a currently ``failed`` Slice.

    The unified recovery policy decides retryability, budget consumption,
    cold-session handling and delay for every failure class (provider,
    context-fit, restart, technical, semantic, budget).
    """
    wid = str(wf["id"])
    step_id = str(step["step_id"])
    stamp = _now_iso(now)
    fc = str(failure_class or step.get("failure_reason") or "")
    run_row = _latest_run(conn, wid, step_id)
    sk = suspend_kind or (run_row or {}).get("suspend_kind")
    base_recovery = int(step.get("recovery_count") or 0)
    policy = recovery_policy(fc, suspend_kind=sk, attempt=base_recovery + 1)
    if not policy.retryable or step.get("failure_reason") == attempt_cleanup.UNCONFIRMED:
        return False
    attempts = (base_recovery + 1 if policy.consume_budget
                else base_recovery)
    if policy.consume_budget and attempts > max_recovery_attempts():
        return False
    note = (_failure_note(conn, step, run_row, fc)
            if policy.cold_session else None)
    delay = policy.delay_seconds
    next_at = (_now_dt(now) + timedelta(seconds=delay)).isoformat()
    schedule = step_recovery.RetrySchedule(
        summary=str(step.get("summary") or "自动恢复重试"),
        failure_reason=fc, recovery_count=attempts,
        next_retry_at=next_at, failure_note=note)
    retried = step_recovery.requeue_step(
        conn, wid, step_id,
        cause=(step_recovery.FAILED_AUTO_RETRY
               if str(step.get("status") or "") == "failed"
               else step_recovery.AUTO_RETRY),
        retry=schedule, now=stamp)
    if not retried:
        return False
    if note:
        clear_slice_session(conn, wf, step, note, daemon=daemon)
    ledger.emit(
        conn, "step.retried", task_id=wf.get("task_id"), workflow_id=wid,
        execution_no=wf.get("execution_no"), step_id=step_id,
        slice_key=step.get("cycle_key"), actor_type="system",
        actor="durable_recovery",
        payload={
            "prev_status": "failed",
            "failure_reason": fc,
            "attempt": attempts,
            "next_retry_at": next_at,
            "reason": "failed_slice_auto_recovery",
            "category": policy.category,
            "policy_reason": policy.reason,
            "context_cleared": bool(note),
        })
    return True


def reopen_lane_queue_skips(
    conn: sqlite3.Connection, wf: dict, *,
    now: str | None = None,
    exclude_failed_ids: Iterable[str] = (),
) -> list[str]:
    """Reopen ``upstream_failed`` Slices that are not explicitly unreachable.

    Explicit same-Cycle/dependency closure is still the only reason to auto
    skip work. Slices skipped earlier because they sat behind a failed
    same-Lane predecessor (old semantics) are returned to ``pending`` so the
    Lane barrier can hold them without discarding the Cycle.
    """
    wid = str(wf["id"])
    stamp = _now_iso(now)
    units = _workflow_units(conn, wid)
    order = readiness.load_cycle_order(conn, wid)
    excluded = {str(item) for item in exclude_failed_ids if str(item)}
    failed_roots = [
        str(unit["id"]) for unit in units
        if str(unit.get("status") or "") in readiness.FAILED_STATUSES
        and str(unit["id"]) not in excluded
    ]
    blocked_closure = set(readiness.downstream_ids(
        units, failed_roots, cycle_order=order, include_lane=False))
    reopened: list[str] = []
    for unit in units:
        sid = str(unit["id"])
        if str(unit.get("status") or "") != "skipped":
            continue
        if str(unit.get("failure_reason") or "") != UPSTREAM_FAILED:
            continue
        if sid in blocked_closure:
            continue
        if step_recovery.requeue_step(
                conn, wid, sid, cause=step_recovery.CLOSURE_REOPEN, now=stamp):
            reopened.append(sid)
    return reopened


def reopen_closure_after_retry(
    conn: sqlite3.Connection, wf: dict, step_id: str, *,
    now: str | None = None,
) -> list[str]:
    """Reopen skipped failure-closure Slices after a failed Slice is retried."""
    return reopen_lane_queue_skips(
        conn, wf, now=now, exclude_failed_ids=(str(step_id),))


def resolve_escalation_for_group(
    conn: sqlite3.Connection, wf: dict, step: dict, *,
    by: str = "human", note: str | None = None, now: str | None = None,
    force: bool = False,
) -> bool:
    group = escalation_group(wf, step)
    if not force and _group_has_failed(conn, wf["id"], group):
        return False
    return step_failure.resolve_object(
        conn, object_id=group["object_id"], by=by, note=note, now=now)


def on_manual_retry(
    conn: sqlite3.Connection, wf: dict, step: dict, *,
    now: str | None = None, actor: str = "human",
) -> dict:
    """After a slice is requeued by a human: reopen closure + close card."""
    reopened = reopen_closure_after_retry(
        conn, wf, str(step["step_id"]), now=now)
    resolved = resolve_escalation_for_group(
        conn, wf, step, by=actor, note="step_retried", now=now)
    return {"reopened": reopened, "resolved": resolved}


def retry_cycle(conn: sqlite3.Connection, workflow_id: str, loop_id: str,
                cycle_key: str, *, now: str | None = None,
                actor: str = "human") -> dict:
    """Human option: retry every failed/rejected Slice in one Cycle."""
    from .workflow_common import get_workflow

    wf = get_workflow(conn, workflow_id)
    if wf is None:
        raise LookupError(workflow_id)
    stamp = _now_iso(now)
    rows = [
        row for row in canonical_steps.load_step_rows(conn, workflow_id)
        if str(row.get("loop_id") or "") == str(loop_id or "")
        and str(row.get("cycle_key") or "") == str(cycle_key or "")
        and str(row.get("slice_kind") or "plain") != "loop_header"
        and str(row.get("status") or "") in ("failed", "rejected")
    ]
    if not rows:
        raise ValueError("本轮已没有可重试的失败步骤。")
    retried: list[str] = []
    reopened: list[str] = []
    for step in rows:
        if step_recovery.requeue_step(
                conn, workflow_id, step["step_id"],
                cause=step_recovery.HUMAN_RETRY, now=stamp):
            retried.append(step["step_id"])
            reopened.extend(reopen_closure_after_retry(
                conn, wf, step["step_id"], now=stamp))
    if len(retried) != len(rows):
        raise ValueError("部分步骤状态已变化，请刷新后再试。")
    group = escalation_group(
        wf, {"step_id": retried[0],
             "loop_id": loop_id, "cycle_key": cycle_key,
             "slice_kind": "loop_body"})
    resolved = step_failure.resolve_object(
        conn, object_id=group["object_id"], by=actor,
        note="cycle_retried", now=stamp)
    return {
        "workflow_id": workflow_id, "loop_id": loop_id,
        "cycle_key": cycle_key, "retried": retried,
        "reopened": list(dict.fromkeys(reopened)), "resolved": resolved,
    }


def skip_failed_slice(conn: sqlite3.Connection, workflow_id: str,
                      step_id: str, *, now: str | None = None,
                      actor: str = "human") -> dict:
    """Human option: explicitly skip one failed Slice and unblock its closure."""
    from .workflow_common import get_workflow

    wf = get_workflow(conn, workflow_id)
    if wf is None:
        raise LookupError(workflow_id)
    step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
    if step is None:
        raise LookupError(step_id)
    if str(step.get("status") or "") not in readiness.FAILED_STATUSES:
        raise ValueError(f"step {step_id} is {step.get('status')}; only failed steps can be skipped")
    stamp = _now_iso(now)
    reopened = reopen_closure_after_retry(
        conn, wf, step_id, now=stamp)
    changed = workflow_state.transition_step(
        conn, workflow_id, step_id, "skipped",
        from_statuses=("failed", "rejected"),
        fields={
            "summary": "人工显式跳过",
            "failure_reason": step.get("failure_reason"),
            "next_retry_at": None, "lease_id": None, "fence_token": 0,
            "ended_at": stamp,
        }, now=stamp)
    if not changed:
        raise ValueError("步骤状态已变化，未执行跳过。")
    if step.get("failure_reason") == "rework_escalated":
        from . import rework_closure
        rework_closure.resolve_step_escalation(
            conn, workflow_id, step_id, by=actor, note="step_skipped", now=stamp)
    resolved = resolve_escalation_for_group(
        conn, wf, step, by=actor, note="step_skipped", now=stamp)
    return {"workflow_id": workflow_id, "step_id": step_id,
            "skipped": bool(changed), "reopened": reopened,
            "resolved": resolved}


def request_cindy_revision(conn: sqlite3.Connection, *, task_id: str,
                           message: str, workflow_id: str | None = None,
                           step_id: str | None = None,
                           now: str | None = None) -> dict:
    """Human option: route an escalation to Cindy for workflow revision."""
    from . import tasks as tasks_service

    result = tasks_service.mention(
        conn, str(task_id), "human", "cindy", str(message),
        step_id=step_id, notify=True, enqueue_delivery=True)
    conn.commit()
    return {"workflow_id": workflow_id, "step_id": step_id,
            "target": "cindy", "mention": result}


def inbox_options(conn: sqlite3.Connection, todo: human_todos.HumanTodo) -> list[str]:
    """Only offer actions for the live failure described by this human card."""
    from ..util import ConflictError
    from . import retry_gate

    ctx = todo.context if isinstance(todo.context, dict) else {}
    if (todo.source != step_failure.TODO_SOURCE
            or todo.kind is not human_todos.HumanTodoKind.L2_REQUEST
            or todo.state is not human_todos.HumanTodoState.OPEN
            or todo.object_type != "workflow_step" or todo.action != step_failure.TODO_ACTION
            or not ctx.get("recovery_aggregate") or not isinstance(ctx.get("options"), list)
            or ctx.get("failure_class") in retry_gate.CONTEXT_FAILURE_CLASSES):
        return []
    try:
        target = retry_gate.validate_retry_target(
            conn, ctx.get("workflow_id"), ctx.get("step_id"))
    except (LookupError, ConflictError):
        return []
    step = target["step"]
    group = escalation_group(target["workflow"], step)
    if (not target["task"] or target["workflow"]["task_id"] != todo.task_id
            or group["object_id"] != todo.object_id
            or step["status"] not in ("failed", "rejected")
            or step.get("failure_reason") in retry_gate.CONTEXT_FAILURE_CLASSES):
        return []
    options = [key for key in OPTION_ORDER if key in ctx["options"]]
    if (group["group_type"] != "cycle" or group["cycle_key"] != ctx.get("cycle_key")
            or group["loop_id"] != ctx.get("loop_id")):
        options = [key for key in options if key != OPTION_RETRY_CYCLE]
    if (step.get("kind") == "decision" and step.get("failure_reason") == "rework_escalated"
            and group["group_type"] == "cycle"):
        options = [key for key in options if key != OPTION_RETRY_SLICE]
    return options


def apply_escalation_option(
    conn: sqlite3.Connection, todo_id_or_key, option: str, *,
    now: str | None = None, actor: str = "human",
) -> dict:
    """Execute one of the four options carried by an escalation HumanTodo."""
    from . import human_todos

    todo = human_todos.get(conn, todo_id_or_key)
    if todo is None:
        raise LookupError("human todo not found")
    if (todo.state is not human_todos.HumanTodoState.OPEN
            or todo.source != step_failure.TODO_SOURCE):
        raise ValueError("只能处理仍开放的步骤失败待办。")
    context = todo.context if isinstance(todo.context, dict) else {}
    workflow_id = str(context.get("workflow_id") or "")
    step_id = str(context.get("step_id") or "")
    option = str(option or "")
    if option == OPTION_RETRY_SLICE:
        from . import workflow_execution
        if not workflow_id or not step_id:
            raise ValueError("escalation todo has no workflow/step target")
        result = workflow_execution.retry_step(conn, workflow_id, step_id)
        retried = (bool(result.get("retried", True))
                   if isinstance(result, dict) else True)
        out = {"option": option, "workflow_id": workflow_id,
               "step_id": step_id, "retried": retried}
        if isinstance(result, dict) and result.get("auto_remediation") is not None:
            out["status"] = "auto_remediation"
            out["auto_remediation"] = result["auto_remediation"]
        return out
    if option == OPTION_RETRY_CYCLE:
        if not context.get("loop_id") or not context.get("cycle_key"):
            raise ValueError("该步骤不属于循环，不能重试整轮。")
        from . import retry_gate
        failed = _failed_rows(conn, workflow_id, context)
        if {r["step_id"] for r in failed} != set(context.get("failed_slice_ids") or []):
            raise ValueError("本轮失败步骤已变化，请刷新后再试。")
        for row in failed:
            triage = retry_gate.preflight_retry_action(conn, workflow_id, row["step_id"])
            if triage["action"] != retry_gate.ACTION_RETRY:
                raise ValueError("本轮仍需补齐证据，请先处理对应步骤。")
        result = retry_cycle(
            conn, workflow_id, str(context.get("loop_id") or ""),
            str(context.get("cycle_key") or ""), now=now, actor=actor)
        conn.commit()
        return {"option": option, **result}
    if option == OPTION_SKIP_SLICE:
        result = skip_failed_slice(
            conn, workflow_id, step_id, now=now, actor=actor)
        conn.commit()
        return {"option": option, **result}
    if option == OPTION_REVISE_WITH_CINDY:
        # Write the resolution and outbox job in the same transaction. The
        # mention writer commits both. A failed send rolls back in the UoW.
        rows = _failed_rows(conn, workflow_id, context)
        human_todos.upsert(
            conn, *todo.key, todo.kind, source=todo.source, title=todo.title,
            blocking=todo.blocking, task_id=todo.task_id, due_at=todo.due_at,
            provenance=todo.provenance, expected_action=todo.expected_action,
            evidence_refs=todo.evidence_refs, now=now,
            context={**context, "revision_failures": _failure_stamp(rows)})
        human_todos.resolve(
            conn, todo.id, by=actor, note="revision_requested", now=now)
        result = request_cindy_revision(
            conn, task_id=str(todo.task_id or ""),
            workflow_id=workflow_id, step_id=step_id or None,
            message=(
                f"恢复预算耗尽，请修订工作流：{todo.title}。"
                f"失败 Slice：{', '.join(context.get('failed_slice_ids') or [])}"),
            now=now)
        return {"option": option, **result}
    raise ValueError(f"unknown escalation option: {option!r}")


# ---- scheduler scan --------------------------------------------------------


def _refine_failure_class(conn: sqlite3.Connection, wid: str, step: dict,
                          raw_class: str) -> str:
    """Use the persisted Run class for provider limits, including legacy rows."""
    fc = str(raw_class or "").strip()
    if fc not in ("", "agent_error") and not fc.startswith("agent_exit_"):
        return fc
    run_row = _latest_run(conn, wid, str(step.get("step_id") or ""))
    if run_row is None:
        return fc
    run_fc = str(run_row.get("failure_class") or "")
    if run_fc in PROVIDER_LIMIT_FAILURE_CLASSES:
        return run_fc
    if run_fc and run_fc not in ("agent_error",) and not run_fc.startswith(
            "agent_exit_"):
        return run_fc
    try:
        from . import runs as runs_service
        tail = runs_service.read_log_tail_text(
            run_row.get("log_path"), limit=32_000)
    except Exception:  # noqa: BLE001 — evidence read must not block recovery
        tail = ""
    evidence_text = "\n".join((str(step.get("summary") or ""),
                              str(run_row.get("failure_message") or ""), tail))
    outage = failure_taxonomy.network_outage_failure(evidence_text)
    return outage or fc


def _note_provider_retry(conn: sqlite3.Connection, wf: dict, step: dict,
                         *, failure_class: str, reason: str,
                         now: str) -> None:
    """Keep provider policy/cards attached to a unified retry schedule."""
    wid = str(wf["id"])
    step_id = str(step["step_id"])
    if str(step.get("slice_kind") or "") not in ("loop_body", "loop_slice"):
        try:
            from . import runtime_quota, step_failure
            step_failure.escalate(
                conn, workflow_id=wid, step_id=step_id,
                task_id=wf.get("task_id"), role_slug=step.get("role_slug"),
                reason=reason, failure_class=failure_class,
                runtime_id=runtime_quota.runtime_of_role(
                    conn, step.get("role_slug")),
                now=now)
        except Exception:  # noqa: BLE001 — card refresh must not block retry
            pass
    try:
        ledger.emit_activity(
            conn, task_id=wf.get("task_id"), role_slug="workflow",
            kind="comment",
            payload=json.dumps({
                "body": (
                    f"工作流步骤「{step.get('title') or step_id}」"
                    f"（{step.get('role_slug') or '-'}）因配额/限流"
                    f"（{failure_class}）暂停，已安排自动重试；"
                    "也可在收件箱点击「恢复运行时并重试」或重试该步骤。"),
                "event": "step_retry_scheduled", "workflow_id": wid,
                "step_id": step_id, "failure_class": failure_class,
                "auto_recovered": 0}, ensure_ascii=False),
            now=now)
    except Exception:  # noqa: BLE001 — comment is best-effort context
        pass


def scan_failed_slices(conn: sqlite3.Connection, *, now: str | None = None,
                       daemon=None, limit: int = 50,
                       after: tuple[str, str, str] | None = None) -> dict:
    """Scan one page. Open escalations remain failed, so rotate past them."""
    stamp = _now_iso(now)
    limit = max(1, int(limit))
    rows = conn.execute(
        "WITH failures AS ("
        "SELECT s.workflow_id, s.slice_id AS step_id, w.task_id, "
        "       w.execution_no, "
        "       COALESCE(s.ended_at, s.updated_at, '') AS sort_ts "
        "  FROM workflow_slices s JOIN workflows w ON w.id=s.workflow_id "
        "  JOIN tasks t ON t.id=w.task_id "
        " WHERE s.status='failed' AND w.status='running' "
        "   AND t.status NOT IN ('done','closed') AND t.archived_at IS NULL "
        "UNION ALL "
        "SELECT s.workflow_id, s.step_id, w.task_id, w.execution_no, "
        "       COALESCE(s.ended_at, s.updated_at, '') AS sort_ts "
        "  FROM workflow_steps s JOIN workflows w ON w.id=s.workflow_id "
        "  JOIN tasks t ON t.id=w.task_id "
        " WHERE s.status='failed' AND w.status='running' "
        "   AND t.status NOT IN ('done','closed') AND t.archived_at IS NULL "
        "   AND NOT EXISTS (SELECT 1 FROM workflow_slices c "
        "                   WHERE c.workflow_id=s.workflow_id AND c.slice_id=s.step_id) "
        ") SELECT * FROM failures WHERE (sort_ts, workflow_id, step_id) > (?, ?, ?) "
        "ORDER BY sort_ts, workflow_id, step_id LIMIT ?",
        (*(after or ("", "", "")), limit + 1)).fetchall()
    cursor = None
    if len(rows) > limit:
        rows.pop()
        last = rows[-1]
        cursor = (last["sort_ts"], last["workflow_id"], last["step_id"])
    report = {"retried": [], "escalated": [], "deduped": [], "skipped": [],
              "reopened": [], "next_cursor": cursor}
    for raw in rows:
        wid = str(raw["workflow_id"])
        sid = str(raw["step_id"])
        step = canonical_steps.get_step_row(conn, wid, sid)
        if step is None or str(step.get("status") or "") != "failed":
            continue
        fc = _refine_failure_class(conn, wid, step, str(step.get("failure_reason") or ""))
        wf = {
            "id": wid, "task_id": raw["task_id"],
            "execution_no": raw["execution_no"],
        }
        policy = recovery_policy(fc)
        run_row = _latest_run(conn, wid, sid)
        retryable = (
            config.AUTO_RECOVER_ENABLED and policy.retryable
            and (not policy.consume_budget
                 or int(step.get("recovery_count") or 0) < max_recovery_attempts())
        )
        if retryable and schedule_automatic_retry(
                conn, wf, step, failure_class=fc, now=stamp, daemon=daemon,
                suspend_kind=(run_row or {}).get("suspend_kind")):
            report["retried"].append(f"{wid}:{sid}")
            if policy.category == CATEGORY_PROVIDER:
                _note_provider_retry(
                    conn, wf, step, failure_class=fc,
                    reason=str(step.get("summary") or fc), now=stamp)
            report["reopened"].extend(
                reopen_lane_queue_skips(conn, wf, now=stamp))
            continue
        if str(step.get("failure_reason") or "") != fc:
            workflow_state.update_step_fields(
                conn, wid, sid, {"failure_reason": fc})
        outcome = record_terminal_failure(
            conn, wf, step, reason=str(step.get("summary") or fc),
            failure_class=fc, now=stamp, daemon=daemon)
        if outcome.get("deduped"):
            report["deduped"].append(f"{wid}:{sid}")
        else:
            report["escalated"].append(f"{wid}:{sid}")
        report["skipped"].extend(outcome.get("skipped") or [])
        report["reopened"].extend(
            reopen_lane_queue_skips(conn, wf, now=stamp))
    return report


__all__ = [
    "AUDIT_ESCALATED", "CATEGORY_BUDGET", "CATEGORY_CONTEXT_FIT",
    "CATEGORY_INFRASTRUCTURE", "CATEGORY_PROVIDER", "CATEGORY_RESTART",
    "CATEGORY_SEMANTIC", "CATEGORY_TECHNICAL", "CONTEXT_FIT_FAILURE_CLASSES",
    "OPTION_LABELS", "TRANSIENT_INFRASTRUCTURE_FAILURE_CLASSES",
    "OPTION_ORDER", "OPTION_RETRY_CYCLE", "OPTION_RETRY_SLICE",
    "OPTION_REVISE_WITH_CINDY", "OPTION_SKIP_SLICE", "RecoveryPolicy",
    "SEMANTIC_FAILURE_CLASSES", "UPSTREAM_FAILED",
    "apply_escalation_option", "classifier_metadata", "cleanup_failed_closure",
    "escalation_group", "failure_category", "is_retryable_class",
    "max_recovery_attempts", "on_manual_retry", "record_terminal_failure",
    "recovery_policy", "reopen_closure_after_retry",
    "reopen_lane_queue_skips", "request_cindy_revision",
    "resolve_escalation_for_group", "retry_backoff_seconds", "retry_cycle",
    "scan_failed_slices", "schedule_automatic_retry", "skip_failed_slice",
]
