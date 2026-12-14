"""R0 context shaping execution (#384).

The policy decides; this module performs the cheapest mechanical remedy:
drop the failed Native Session, write a bounded shaping note into the retry
CIC, and reset the step through the normal failed/retry lifecycle. It never
creates a Slice/Step, changes acceptance or releases a HITL gate.

The caller (``fail_step``) owns the transaction and the final failure path.
"""
from __future__ import annotations

import random
import sqlite3
from datetime import datetime, timedelta, timezone

from ..util import jloads, now_iso
from . import context_fit, context_policy, ledger, workflow_state

TRIGGER_BY_FAILURE = {
    "context_rotation_loop": context_fit.TRIGGER_ROTATION_LOOP,
    "context_overflow": context_fit.TRIGGER_OVERFLOW,
}

SHAPING_HEADER = "## Context shaping (R0)"


def _get(row, key, default=None):
    if row is None:
        return default
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        try:
            return row.get(key, default)
        except AttributeError:
            return default


def _latest_evidence(conn: sqlite3.Connection, run_id: str) -> dict:
    row = conn.execute(
        "SELECT evidence_json FROM context_remediations WHERE run_id=? "
        "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    if row is None:
        return {}
    value = jloads(row["evidence_json"], {})
    return value if isinstance(value, dict) else {}


def build_shaping_note(conn: sqlite3.Connection, run_id: str, cause,
                       run_row=None) -> str:
    """Bounded mechanical guidance for the cold retry (never raw content)."""
    evidence = _latest_evidence(conn, run_id)
    cause_text = getattr(cause, "value", cause)
    lines = [
        SHAPING_HEADER,
        f"上一次上下文装不下（原因：{cause_text}）。旧会话已清空，本次按以下方式继续：",
    ]
    cold = int(evidence.get("cold_cic_tokens") or 0)
    tool = int(evidence.get("tool_output_tokens") or 0)
    payload = int(evidence.get("payload_chars") or 0)
    if cold > 0:
        lines.append(
            f"- 上次冷 CIC 约 {cold} tokens；先看结构与指针，不要整段重读。")
    if tool > 0:
        lines.append(
            f"- 上次工具输出约 {tool} tokens；先写入文件，只回传路径 + 行范围 + 结论。")
    if payload > 0:
        lines.append("- 附件/长材料用文件引用，不要内联。")
    lines.extend([
        "- 不要整文件读取；先列路径/摘要，按需 head/tail/grep。",
        "- 不要重复读取已读文件；先看进度便签/已读清单。",
        "- 验收项、依赖边和 HITL 不变。",
    ])
    # Human-supplied context is first-class evidence: keep it in the retry
    # note (bounded) even though the machine session is cleared.
    human = str(
        _get(run_row, "wake_note") or _get(run_row, "prompt") or "").strip()
    if human:
        lines.append("\n## 人工补充（保留）\n" + human[:2000])
    return "\n".join(lines)


def _clear_session(conn: sqlite3.Connection, wf: dict, step: dict,
                   note: str, *, daemon=None) -> None:
    """Drop only the failed Slice slot so the retry cannot resume it."""
    from . import daemon as daemon_service
    from . import daemon_common

    role = step.get("role_slug")
    task_id = wf.get("task_id")
    slice_id = str(step.get("step_id") or "") or None
    stage = step.get("stage")
    mgr = daemon
    if mgr is None:
        try:
            mgr = daemon_service.get_manager()
        except Exception:  # noqa: BLE001 — persistent-slot clear still runs
            mgr = None
    if mgr is not None:
        try:
            mgr.mark_needs_fresh_context(
                role, note, task_id=task_id, slice_id=slice_id, stage=stage)
        except Exception:  # noqa: BLE001
            pass
    key = daemon_common.context_key(
        task_id, step.get("cycle_key"), stage=stage, slice_id=slice_id)
    daemon_common.clear_session(
        conn, role, note, task_key_value=key, task_id=task_id,
        slice_id=slice_id, stage=stage)


def _emit_once(conn: sqlite3.Connection, action: str, object_id: str,
               payload: dict, now: str) -> None:
    event_type = f"audit.{action}"
    rows = conn.execute(
        "SELECT payload_json FROM events WHERE event_type=? "
        "ORDER BY id DESC LIMIT 200", (event_type,)).fetchall()
    for row in rows:
        data = jloads(row["payload_json"], {})
        if str(data.get("object_id") or "") == object_id:
            return
    ledger.emit_audit(
        conn, role_slug=payload.get("role"), task_id=payload.get("task_id"),
        action=action, payload={**payload, "object_id": object_id}, now=now)


def try_r0(conn: sqlite3.Connection, *, workflow_id: str, wf: dict,
           step: dict, run_row, failure_class: str | None,
           reason: str, category: str, now: str | None = None,
           daemon=None) -> str:
    """Return ``retried`` / ``exhausted`` / ``noop`` for a context-fit failure.

    Only R0 causes are executed here. R1/R2 decisions are left to the normal
    retry path (later tickets); PlanningFeedback/R4 decisions stop automatic
    retries for this step.
    """
    trigger = TRIGGER_BY_FAILURE.get(str(failure_class or ""))
    if trigger is None:
        return "noop"
    run_id = str(_get(run_row, "id") or step.get("run_id") or "")
    if not run_id:
        return "noop"
    stamp = now or now_iso()
    decision = context_fit.record_shadow_classification(
        conn, run_id=run_id, trigger=trigger, workflow_id=workflow_id,
        step_id=step.get("step_id"), task_id=wf.get("task_id"),
        role_slug=step.get("role_slug"), now=stamp, return_existing=True)
    if decision is None:
        return "noop"
    params = dict(decision.parameters or {})
    if params.get("mode") != context_policy.CONTEXT_FIT_MODE_ENFORCE:
        return "noop"

    cause = getattr(decision.cause, "value", decision.cause)
    object_id = f"{workflow_id}:{step.get('step_id')}"
    if decision.level in {
            context_policy.CONTEXT_FIT_PLANNING_FEEDBACK,
            context_policy.CONTEXT_FIT_R4,
    }:
        _emit_once(
            conn, "context.remediation_exhausted", object_id,
            {"task_id": wf.get("task_id"), "workflow_id": workflow_id,
             "step_id": step.get("step_id"), "role": step.get("role_slug"),
             "cause": cause, "level": decision.level,
             "attempt": _get(run_row, "context_rotation_count")},
            stamp)
        return "exhausted"
    if decision.level != context_policy.CONTEXT_FIT_R0:
        # R1/R2 are owned by their own tickets; do not double-retry here.
        return "noop"

    note = build_shaping_note(conn, run_id, decision.cause, run_row=run_row)
    recovery = int(step.get("recovery_count") or 0) + 1
    delay = context_policy.remediation_backoff_seconds(
        recovery,
        base_seconds=float(
            params.get("backoff_base_seconds")
            or context_policy.DEFAULT_CONTEXT_FIT_BACKOFF_BASE_SECONDS),
        max_seconds=float(
            params.get("backoff_max_seconds")
            or context_policy.DEFAULT_CONTEXT_FIT_BACKOFF_MAX_SECONDS),
        jitter=random.random())
    next_at = (datetime.now(timezone.utc)
               + timedelta(seconds=delay)).isoformat()
    retried = workflow_state.reset_step(
        conn, workflow_id, str(step.get("step_id")), from_statuses=("running",),
        fields={
            "run_id": None, "started_at": None, "ended_at": None,
            "summary": reason, "failure_reason": category,
            "recovery_count": recovery, "next_retry_at": next_at,
            "lease_id": None, "fence_token": 0, "nudge_count": 0,
            "last_nudge_at": None, "failure_note": note,
        },
        now=stamp)
    if not retried:
        return "noop"
    try:
        _clear_session(conn, wf, step, note, daemon=daemon)
    except Exception:  # noqa: BLE001 — DB reset still stands
        pass
    _emit_once(
        conn, "context.remediation_attempted",
        f"{object_id}:{recovery}",
        {"task_id": wf.get("task_id"), "workflow_id": workflow_id,
         "step_id": step.get("step_id"), "role": step.get("role_slug"),
         "cause": cause, "level": decision.level, "attempt": recovery,
         "backoff_seconds": delay, "note_chars": len(note)},
        stamp)
    return "retried"


def note_succeeded(conn: sqlite3.Connection, *, workflow_id: str, wf: dict,
                   step: dict, now: str | None = None) -> None:
    """Emit one success audit when a previously shaped step completes."""
    step_id = str(step.get("step_id") or "")
    task_id = wf.get("task_id")
    if not step_id:
        return
    row = conn.execute(
        "SELECT cause, suggested_level, attempt FROM context_remediations "
        "WHERE task_id=? AND step_id=? AND suggested_level=? "
        "ORDER BY id DESC LIMIT 1",
        (task_id, step_id, context_policy.CONTEXT_FIT_R0)).fetchone()
    if row is None:
        return
    _emit_once(
        conn, "context.remediation_succeeded", f"{workflow_id}:{step_id}",
        {"task_id": task_id, "workflow_id": workflow_id, "step_id": step_id,
         "role": step.get("role_slug"), "cause": row["cause"],
         "level": row["suggested_level"], "attempt": row["attempt"]},
        now or now_iso())
