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
from . import (
    context_budget, context_fit, context_fit_escalation, context_fit_policy,
    ledger, planning_feedback, workflow_state,
)

TRIGGER_BY_FAILURE = {
    "context_rotation_loop": context_fit.TRIGGER_ROTATION_LOOP,
    "context_overflow": context_fit.TRIGGER_OVERFLOW,
}

SHAPING_HEADER = "## Context shaping (R0)"
STRATEGY_HEADER = "## Strategy change (R1)"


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


def _manifest_paths(conn: sqlite3.Connection, run_id: str,
                    limit: int = 8) -> list[str]:
    row = conn.execute(
        "SELECT blocks_json FROM context_manifests WHERE run_id=? "
        "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    if row is None:
        return []
    blocks = jloads(row["blocks_json"], [])
    paths: list[str] = []
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict):
            continue
        value = block.get("path") or block.get("source_id") or block.get("name")
        if not value:
            continue
        text = str(value)
        if text not in paths:
            paths.append(text)
        if len(paths) >= limit:
            break
    return paths


def _step_files(step: dict, limit: int = 8) -> list[str]:
    files = [str(path) for path in (step.get("scope_paths") or [])
             if str(path).strip()]
    artifact = step.get("artifact") or {}
    if isinstance(artifact, dict):
        for item in artifact.get("files") or []:
            if isinstance(item, dict) and item.get("path"):
                files.append(str(item["path"]))
    out: list[str] = []
    for path in files:
        if path not in out:
            out.append(path)
        if len(out) >= limit:
            break
    return out


def build_strategy_note(conn: sqlite3.Connection, run_id: str,
                        decision, wf: dict, step: dict,
                        run_row) -> str:
    """Five-line ledger + already-read pointers + a subagent delta."""
    task = None
    task_id = wf.get("task_id")
    if task_id:
        task = conn.execute(
            "SELECT title FROM tasks WHERE id=?", (task_id,)).fetchone()
    objective = str(_get(task, "title") or step.get("title") or "").strip()
    done = str(step.get("summary") or "上一步产出见 evidence").strip()
    next_step = str(step.get("title") or step.get("instructions") or "").strip()
    blockers = str(
        _get(run_row, "failure_message") or step.get("failure_reason")
        or "上下文装不下").strip()
    files = _step_files(step)
    paths = _manifest_paths(conn, run_id)
    for path in paths:
        if path not in files:
            files.append(path)
    action = decision.subagent_action
    lines = [
        STRATEGY_HEADER,
        f"上次上下文装不下的原因：{getattr(decision.cause, 'value', decision.cause)}。",
        "",
        "## 进度便签",
        f"目标：{objective[:300]}",
        f"已完成：{done[:300]}",
        f"下一步：{next_step[:300]}",
        f"阻塞：{blockers[:300]}",
        f"文件：{', '.join(files[:8])[:500] or '见 context manifest'}",
        "",
        "## 已读清单（不要整段重读）",
    ]
    if paths:
        lines.extend(f"- {path}" for path in paths[:8])
    else:
        lines.append("- 无可用 manifest；先列目录/摘要再读。")
    if action == context_fit_policy.SUBAGENT_ENABLE:
        lines.extend([
            "",
            "## 子代理（本次启用）",
            "把跨模块调查拆成 2–3 个单问题只读子代理；"
            "只回传 ≤2K 结论 + 文件/证据指针。",
        ])
    elif action == context_fit_policy.SUBAGENT_DELTA_ONLY:
        lines.extend([
            "",
            "## 子代理（上次已启用，本次只改用法）",
            "禁止父角色读整文件/整日志；只接收路径 + 行范围 + 结论；"
            "收紧摘要到 ≤2K，减少子代理数量。",
        ])
    elif action == context_fit_policy.SUBAGENT_SKIP:
        lines.extend([
            "",
            "## 子代理",
            "本运行时未声明子代理能力；串行处理，先检索/摘要。",
        ])
    lines.extend([
        "",
        "## 检索与卸载",
        "- 先看路径/摘要，按需 head/tail/grep，不要整文件读取。",
        "- 大工具输出先写入文件，只回传路径 + 行范围 + 结论。",
        "- 附件/长材料用文件引用，不要内联。",
        "- 验收项、依赖边和 HITL 不变。",
    ])
    human = str(
        _get(run_row, "wake_note") or _get(run_row, "prompt") or "").strip()
    if human:
        lines.append("\n## 人工补充（保留）\n" + human[:1500])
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


def try_remediation(conn: sqlite3.Connection, *, workflow_id: str, wf: dict,
                    step: dict, run_row, failure_class: str | None,
                    reason: str, category: str, now: str | None = None,
                    daemon=None) -> str:
    """Return ``retried`` / ``exhausted`` / ``noop`` for a context-fit failure.

    R0 and R1 are executed here; R2 is owned by its own ticket.
    PlanningFeedback and R4 stop automatic retries for this step.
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
    cause = getattr(decision.cause, "value", decision.cause)
    object_id = f"{workflow_id}:{step.get('step_id')}"
    extra: dict = {}
    planning_feedback.note_repeat(
        conn, task_id=wf.get("task_id"), workflow_id=workflow_id,
        step_id=step.get("step_id"), role_slug=step.get("role_slug"),
        cause=cause, confidence=decision.confidence, now=stamp)
    # PlanningFeedback is observational: record it in shadow and enforce.
    if decision.level == context_fit_policy.CONTEXT_FIT_PLANNING_FEEDBACK:
        planning_feedback.record(
            conn, cause=cause,
            trigger=planning_feedback.TRIGGER_PLANNING_EXHAUSTED,
            task_id=wf.get("task_id"), workflow_id=workflow_id,
            step_id=step.get("step_id"), role_slug=step.get("role_slug"),
            run_id=run_id, confidence=decision.confidence,
            severity=planning_feedback.SEVERITY_ELEVATED,
            evidence={"level": decision.level, "reason": decision.reason},
            now=stamp)
    params = dict(decision.parameters or {})
    if params.get("mode") != context_fit_policy.CONTEXT_FIT_MODE_ENFORCE:
        return "noop"
    if not params.get("enabled", True):
        return "noop"

    if decision.level in {
            context_fit_policy.CONTEXT_FIT_PLANNING_FEEDBACK,
            context_fit_policy.CONTEXT_FIT_R4,
    }:
        if decision.level == context_fit_policy.CONTEXT_FIT_R4:
            if params.get("requires_acceptance_change"):
                planning_feedback.record(
                    conn, cause=cause,
                    trigger=planning_feedback.TRIGGER_R4_SCOPING,
                    task_id=wf.get("task_id"), workflow_id=workflow_id,
                    step_id=step.get("step_id"),
                    role_slug=step.get("role_slug"), run_id=run_id,
                    confidence=decision.confidence,
                    severity=planning_feedback.SEVERITY_ELEVATED,
                    evidence={"level": decision.level,
                              "reason": decision.reason},
                    now=stamp)
            context_fit_escalation.escalate(
                conn, decision=decision, task_id=wf.get("task_id"),
                workflow_id=workflow_id, step_id=step.get("step_id"),
                role_slug=step.get("role_slug"), run_id=run_id, now=stamp)
        _emit_once(
            conn, "context.remediation_exhausted", object_id,
            {"task_id": wf.get("task_id"), "workflow_id": workflow_id,
             "step_id": step.get("step_id"), "role": step.get("role_slug"),
             "cause": cause, "level": decision.level,
             "attempt": _get(run_row, "context_rotation_count")},
            stamp)
        return "exhausted"
    if decision.level == context_fit_policy.CONTEXT_FIT_R0:
        note = build_shaping_note(
            conn, run_id, decision.cause, run_row=run_row)
        evidence = _latest_evidence(conn, run_id)
        if decision.cause == context_fit_policy.ContextFitCause.MODEL_WINDOW_MISMATCH:
            reported = int(evidence.get("runtime_reported_window") or 0)
            if reported > 0:
                window = context_fit_policy.fit_window_override(
                    reported,
                    evidence.get("model_window") or 0,
                    global_cap=int(params.get("global_cap") or 0))
                context_budget.set_step_override(
                    conn, workflow_id, str(step.get("step_id")),
                    window_tokens=window, now=stamp)
                extra["window_after"] = window
                note += (
                    f"\n\n## 窗口纠正\n本次重试的有效窗口调整为 {window} tokens"
                    "（不超过全局上限）。")
        elif decision.cause == context_fit_policy.ContextFitCause.TOOL_CATALOG_OVERSIZE:
            items = list(evidence.get("tool_catalog_items") or [])
            if items:
                keep = int(
                    evidence.get("tool_catalog_limit_items")
                    or context_fit_policy.DEFAULT_TOOL_CATALOG_LIMIT_ITEMS)
                reduced = context_fit_policy.reduce_tool_catalog(items, keep)
                skills = [item for item in reduced
                          if not item.startswith("mcp:")]
                mcp = [item[4:] for item in reduced
                       if item.startswith("mcp:")]
                context_budget.set_step_override(
                    conn, workflow_id, str(step.get("step_id")),
                    skills=skills, mcp=mcp, now=stamp)
                extra["catalog_keep"] = len(reduced)
                note += (
                    f"\n\n## 工具目录\n本次重试只投影 {len(reduced)} 个目录项；"
                    "角色权限与授权不变。")
    elif decision.level == context_fit_policy.CONTEXT_FIT_R1:
        note = build_strategy_note(
            conn, run_id, decision, wf, step, run_row)
    elif decision.level == context_fit_policy.CONTEXT_FIT_R2:
        try:
            override = context_budget.get_step_override(
                conn, workflow_id, str(step.get("step_id")))
        except Exception:  # noqa: BLE001
            override = None
        current = int((override or {}).get("window_tokens") or 0)
        if not current:
            current = context_fit_policy.R2_BUDGET_START_TOKENS
        next_budget = context_fit_policy.next_r2_budget(current)
        if next_budget <= current:
            context_budget.clear_step_override(
                conn, workflow_id, str(step.get("step_id")))
            planning_feedback.record(
                conn, cause=cause,
                trigger=planning_feedback.TRIGGER_R2_EXHAUSTED,
                task_id=wf.get("task_id"), workflow_id=workflow_id,
                step_id=step.get("step_id"), role_slug=step.get("role_slug"),
                run_id=run_id, confidence=decision.confidence,
                severity=planning_feedback.SEVERITY_ELEVATED,
                evidence={"window_tokens": current,
                          "reason": "r2_exhausted_or_disabled"},
                now=stamp)
            _emit_once(
                conn, "context.remediation_exhausted", object_id,
                {"task_id": wf.get("task_id"), "workflow_id": workflow_id,
                 "step_id": step.get("step_id"),
                 "role": step.get("role_slug"), "cause": cause,
                 "level": decision.level, "window_tokens": current},
                stamp)
            return "exhausted"
        context_budget.set_step_override(
            conn, workflow_id, str(step.get("step_id")),
            window_tokens=next_budget, now=stamp)
        evidence = _latest_evidence(conn, run_id)
        planning_feedback.record(
            conn, cause=cause, trigger=planning_feedback.TRIGGER_R2_USED,
            task_id=wf.get("task_id"), workflow_id=workflow_id,
            step_id=step.get("step_id"), role_slug=step.get("role_slug"),
            run_id=run_id, confidence=decision.confidence,
            severity=planning_feedback.SEVERITY_LOW,
            evidence={
                "window_before": current,
                "window_after": next_budget,
                "acceptance_item_count": evidence.get("acceptance_item_count"),
                "artifact_count": evidence.get("artifact_count"),
            }, now=stamp)
        extra["window_before"] = current
        extra["window_after"] = next_budget
        note = (
            "## Budget ladder (R2)\n"
            f"本次重试的有效窗口从 {current} 提升到 {next_budget} tokens；"
            "只对 intrinsic_scope 生效，步骤结束后回收。\n"
            "- 预算变大也不要整文件读取；仍先看路径/摘要。\n"
            "- 验收项、依赖边和 HITL 不变。"
        )
    else:
        return "noop"
    recovery = int(step.get("recovery_count") or 0) + 1
    delay = context_fit_policy.remediation_backoff_seconds(
        recovery,
        base_seconds=float(
            params.get("backoff_base_seconds")
            or context_fit_policy.DEFAULT_CONTEXT_FIT_BACKOFF_BASE_SECONDS),
        max_seconds=float(
            params.get("backoff_max_seconds")
            or context_fit_policy.DEFAULT_CONTEXT_FIT_BACKOFF_MAX_SECONDS),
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
         "backoff_seconds": delay, "note_chars": len(note), **extra},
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
        "WHERE task_id=? AND step_id=? AND suggested_level IN (?,?,?) "
        "ORDER BY id DESC LIMIT 1",
        (task_id, step_id, context_fit_policy.CONTEXT_FIT_R0,
         context_fit_policy.CONTEXT_FIT_R1,
         context_fit_policy.CONTEXT_FIT_R2)).fetchone()
    if row is None:
        return
    _emit_once(
        conn, "context.remediation_succeeded", f"{workflow_id}:{step_id}",
        {"task_id": task_id, "workflow_id": workflow_id, "step_id": step_id,
         "role": step.get("role_slug"), "cause": row["cause"],
         "level": row["suggested_level"], "attempt": row["attempt"]},
        now or now_iso())
    # Revert the R2 window (and any R0 catalog reduction) after the step.
    context_budget.clear_step_override(conn, workflow_id, step_id)
