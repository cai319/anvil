"""Blockage record with a reason timeline (#304).

Replaces the one-shot ``task_starvation`` row with a record keyed by
``(task_id, blocker fingerprint)``. The record keeps the reason history and a
reason hash, the first/last time the blocker was observed, the last run failure
class and log-tail reference, and alert state. A changed reason hash re-alerts;
the same hash does not.

Two distinct facts share one record:

* **gate blockage** — the run never started because a governance gate denied
  the claim/wake. Recorded by the scheduler's todo scan.
* **execution failure** — the run started and failed. Recorded from the run
  status path (``services.runs.set_status``) with the canonical failure class
  and log-tail reference from the failure taxonomy (#301).

The record clears when the task leaves ``todo`` or the blocker resolves. The
legacy ``task_starvation`` table is still written/read for gate blockage so old
rows (and the projection/metrics that read them) keep working during the
transition.

Escalation / HumanTodo dedupe (one escalation per blocker, L2/L3 routing) is
owned by #307; this module only exposes the reason hash and alert state that
escalation needs.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone

from .. import config
from ..util import jdumps, jloads, now_iso
from . import ledger

#: Fingerprint used when the task has no parent step to key on.
DEFAULT_FINGERPRINT = "task"
#: Keep the timeline bounded; the alert only needs the recent reasons.
MAX_REASON_HISTORY = 50


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _normalize_reason(reason: str | None) -> str:
    return " ".join(str(reason or "").split()) or "blocked by governance"


def reason_hash(reason: str | None) -> str:
    """Stable hash of the normalized reason text (whitespace-insensitive)."""
    return hashlib.sha256(_normalize_reason(reason).encode("utf-8")).hexdigest()


def _earliest(*values: str | None) -> str:
    parsed = [(_parse(v), str(v)) for v in values if v]
    parsed = [(dt, raw) for dt, raw in parsed if dt is not None]
    if not parsed:
        return now_iso()
    return min(parsed, key=lambda item: item[0])[1]


def default_fingerprint(conn: sqlite3.Connection, task_id: str) -> str:
    """Stable blocker identity for a task.

    A delegation/dispatch child's parent step is the natural blocker identity:
    a gate denial and a later run failure for the same child must coexist on one
    record. Tasks without a parent step use a task-level fingerprint.
    """
    try:
        row = conn.execute(
            "SELECT parent_workflow_id, parent_step_id FROM tasks WHERE id=?",
            (task_id,)).fetchone()
    except sqlite3.OperationalError:
        return DEFAULT_FINGERPRINT
    if row is None:
        return DEFAULT_FINGERPRINT
    step_id = str(row["parent_step_id"] or "").strip()
    if not step_id:
        return DEFAULT_FINGERPRINT
    wf_id = str(row["parent_workflow_id"] or "").strip() or "-"
    return f"step:{wf_id}:{step_id}"


# ---------------------------------------------------------------------------
# Read model
# ---------------------------------------------------------------------------

def _decode(row) -> dict:
    record = dict(row)
    record["reason_history"] = jloads(
        record.get("reason_history_json"), []) or []
    ref = record.get("failure_log_tail_ref")
    if isinstance(ref, str):
        record["failure_log_tail_ref"] = jloads(ref, None)
    # #306: structured claim-denial facts (same object as the HTTP 409).
    facts = record.get("gate_facts_json")
    if isinstance(facts, str):
        record["gate_facts"] = jloads(facts, None)
    elif "gate_facts" not in record:
        record["gate_facts"] = None
    return record


def _canonical_row(conn: sqlite3.Connection, task_id: str,
                   fingerprint: str | None) -> dict | None:
    q = "SELECT * FROM task_blockage WHERE task_id=?"
    params: list = [task_id]
    if fingerprint is not None:
        q += " AND blocker_fingerprint=?"
        params.append(fingerprint)
    q += " ORDER BY last_seen_at DESC, rowid DESC"
    try:
        row = conn.execute(q, params).fetchone()
    except sqlite3.OperationalError:
        return None
    return _decode(row) if row is not None else None


def _legacy_row(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT task_id, reason, first_seen_at, last_seen_at, alerted_at "
        "FROM task_starvation WHERE task_id=?", (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _legacy_record(conn: sqlite3.Connection, task_id: str) -> dict | None:
    """Expose a legacy row in the blockage-record shape (readability)."""
    legacy = _legacy_row(conn, task_id)
    if legacy is None:
        return None
    reason = _normalize_reason(legacy.get("reason"))
    rh = reason_hash(reason)
    alerted_at = legacy.get("alerted_at")
    return {
        "task_id": task_id,
        "blocker_fingerprint": DEFAULT_FINGERPRINT,
        "kind": "gate",
        "reason": reason,
        "reason_hash": rh,
        "reason_history": [{
            "at": legacy.get("first_seen_at"), "kind": "gate",
            "reason": reason, "hash": rh,
        }],
        "first_seen_at": legacy.get("first_seen_at"),
        "last_seen_at": legacy.get("last_seen_at"),
        "gate_blocked_at": legacy.get("first_seen_at"),
        "last_run_failed_at": None,
        "last_failure_class": None,
        "failure_log_tail_ref": None,
        "alert_state": "alerted" if alerted_at else "pending",
        "alerted_at": alerted_at,
        "last_alert_reason_hash": rh if alerted_at else None,
        "gate_facts": None,
    }


def get(conn: sqlite3.Connection, task_id: str, *,
        blocker_fingerprint: str | None = None) -> dict | None:
    """Return the blockage record for a task (canonical, then legacy fallback)."""
    record = _canonical_row(conn, task_id, blocker_fingerprint)
    if record is not None:
        return record
    return _legacy_record(conn, task_id)


def list_records(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """All blockage records for a task (one per blocker fingerprint)."""
    try:
        rows = conn.execute(
            "SELECT * FROM task_blockage WHERE task_id=? "
            "ORDER BY last_seen_at DESC, rowid DESC", (task_id,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if rows:
        return [_decode(r) for r in rows]
    legacy = _legacy_record(conn, task_id)
    return [legacy] if legacy is not None else []


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

def _append_history(existing: dict | None, *, kind: str, reason: str,
                    stamp: str, failure_class: str | None = None) -> tuple[str, list]:
    rh = reason_hash(reason)
    history = list((existing or {}).get("reason_history") or [])
    changed = not history or history[-1].get("hash") != rh
    if changed:
        entry = {"at": stamp, "kind": kind, "reason": reason, "hash": rh}
        if failure_class:
            entry["failure_class"] = failure_class
        history.append(entry)
        history = history[-MAX_REASON_HISTORY:]
    return rh, history


def _task_is_blockable(conn: sqlite3.Connection, task_id: str | None) -> bool:
    if not task_id:
        return False
    row = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?", (task_id,)).fetchone()
    return bool(row is not None and row["status"] == "todo"
                and not row["archived_at"])


def _upsert_legacy_gate(conn: sqlite3.Connection, task_id: str, reason: str,
                        first_seen: str, stamp: str) -> None:
    """Mirror a gate observation into the legacy table.

    The legacy table has no reason hash; a changed reason resets ``alerted_at``
    so the old alert path re-fires, matching the new hash-based re-alert.
    """
    existing = _legacy_row(conn, task_id)
    if existing is None:
        conn.execute(
            "INSERT INTO task_starvation "
            "(task_id, reason, first_seen_at, last_seen_at, alerted_at) "
            "VALUES (?,?,?,?,NULL)",
            (task_id, reason, first_seen, stamp))
        return
    alerted_at = existing.get("alerted_at")
    if _normalize_reason(existing.get("reason")) != reason:
        alerted_at = None
    conn.execute(
        "UPDATE task_starvation SET reason=?, first_seen_at=?, last_seen_at=?, "
        "alerted_at=? WHERE task_id=?",
        (reason, first_seen, stamp, alerted_at, task_id))


def observe_gate(conn: sqlite3.Connection, task_id: str, reason: str,
                 now: str | None = None, *,
                 blocker_fingerprint: str | None = None,
                 facts: dict | None = None) -> dict | None:
    """Record that a governance gate denied the claim/wake (run never started).

    ``facts`` is the structured claim-denial object (#306). It is stored verbatim
    so the visible alert and the HTTP 409 explain the same pool/count/limit/
    occupants, without either side parsing the prose ``reason``.
    """
    stamp = now or now_iso()
    reason = _normalize_reason(reason)
    if not _task_is_blockable(conn, task_id):
        return get(conn, task_id, blocker_fingerprint=blocker_fingerprint)
    fingerprint = blocker_fingerprint or default_fingerprint(conn, task_id)
    existing = _canonical_row(conn, task_id, fingerprint)
    legacy = _legacy_row(conn, task_id)
    first_seen = _earliest(
        stamp,
        (existing or {}).get("first_seen_at"),
        (legacy or {}).get("first_seen_at"))
    rh, history = _append_history(
        existing, kind="gate", reason=reason, stamp=stamp)
    gate_blocked_at = (existing or {}).get("gate_blocked_at") or first_seen
    kind = "both" if (existing or {}).get("last_run_failed_at") else "gate"
    facts_json = (jdumps(facts) if facts is not None
                  else (existing or {}).get("gate_facts_json"))
    if existing is None:
        conn.execute(
            "INSERT INTO task_blockage "
            "(task_id, blocker_fingerprint, kind, reason, reason_hash, "
            " reason_history_json, first_seen_at, last_seen_at, gate_blocked_at, "
            " gate_facts_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (task_id, fingerprint, kind, reason, rh, jdumps(history),
             first_seen, stamp, gate_blocked_at, facts_json))
    else:
        conn.execute(
            "UPDATE task_blockage SET kind=?, reason=?, reason_hash=?, "
            "reason_history_json=?, first_seen_at=?, last_seen_at=?, "
            "gate_blocked_at=?, gate_facts_json=? "
            "WHERE task_id=? AND blocker_fingerprint=?",
            (kind, reason, rh, jdumps(history), first_seen, stamp,
             gate_blocked_at, facts_json, task_id, fingerprint))
    _upsert_legacy_gate(conn, task_id, reason, first_seen, stamp)
    return get(conn, task_id, blocker_fingerprint=fingerprint)


def record(conn: sqlite3.Connection, task_id: str, reason: str,
           now: str | None = None) -> dict | None:
    """Backwards-compatible alias for :func:`observe_gate`."""
    return observe_gate(conn, task_id, reason, now)


def observe_run_failure(conn: sqlite3.Connection, task_id: str | None,
                        failure_class: str | None,
                        failure_log_tail_ref: dict | None = None,
                        now: str | None = None, *,
                        reason: str | None = None,
                        blocker_fingerprint: str | None = None) -> dict | None:
    """Record that a started run failed (canonical class + log-tail reference).

    The task must still be in ``todo`` (the delegation/dispatch pre-claim case);
    a record for a task that already left ``todo`` is not a blockage and is not
    created.
    """
    if not _task_is_blockable(conn, task_id):
        return None
    stamp = now or now_iso()
    failure_class = str(failure_class or "unknown_failure")
    reason = _normalize_reason(
        reason or f"run failed: {failure_class}")
    fingerprint = blocker_fingerprint or default_fingerprint(conn, task_id)
    existing = _canonical_row(conn, task_id, fingerprint)
    legacy = _legacy_row(conn, task_id)
    first_seen = _earliest(
        stamp,
        (existing or {}).get("first_seen_at"),
        (legacy or {}).get("first_seen_at"))
    rh, history = _append_history(
        existing, kind="run_failure", reason=reason, stamp=stamp,
        failure_class=failure_class)
    gate_blocked_at = (existing or {}).get("gate_blocked_at")
    kind = "both" if gate_blocked_at else "run_failure"
    ref_json = jdumps(failure_log_tail_ref) if failure_log_tail_ref else None
    if existing is None:
        conn.execute(
            "INSERT INTO task_blockage "
            "(task_id, blocker_fingerprint, kind, reason, reason_hash, "
            " reason_history_json, first_seen_at, last_seen_at, "
            " last_run_failed_at, last_failure_class, failure_log_tail_ref) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, fingerprint, kind, reason, rh, jdumps(history),
             first_seen, stamp, stamp, failure_class, ref_json))
    else:
        conn.execute(
            "UPDATE task_blockage SET kind=?, reason=?, reason_hash=?, "
            "reason_history_json=?, first_seen_at=?, last_seen_at=?, "
            "last_run_failed_at=?, last_failure_class=?, failure_log_tail_ref=? "
            "WHERE task_id=? AND blocker_fingerprint=?",
            (kind, reason, rh, jdumps(history), first_seen, stamp, stamp,
             failure_class, ref_json, task_id, fingerprint))
    return get(conn, task_id, blocker_fingerprint=fingerprint)


def clear(conn: sqlite3.Connection, task_id: str, *,
          blocker_fingerprint: str | None = None) -> None:
    """Remove the record when the task leaves ``todo`` or the blocker resolves."""
    if blocker_fingerprint is None:
        conn.execute("DELETE FROM task_blockage WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM task_starvation WHERE task_id=?", (task_id,))
        _resolve_escalations(conn, task_id)
        return
    conn.execute(
        "DELETE FROM task_blockage WHERE task_id=? AND blocker_fingerprint=?",
        (task_id, blocker_fingerprint))
    remaining = conn.execute(
        "SELECT 1 FROM task_blockage WHERE task_id=? LIMIT 1",
        (task_id,)).fetchone()
    if remaining is None:
        conn.execute("DELETE FROM task_starvation WHERE task_id=?", (task_id,))
        _resolve_escalations(conn, task_id)


def _resolve_escalations(conn: sqlite3.Connection, task_id: str) -> None:
    """Resolve the one human escalation tied to a cleared blocker (#307)."""
    from . import blocker_escalation  # lazy: avoids an import cycle

    blocker_escalation.resolve_for_task(
        conn, task_id, by="system", note="blocker_cleared")


def prune(conn: sqlite3.Connection) -> int:
    """Drop records for tasks that are no longer in ``todo``."""
    in_todo = ("SELECT id FROM tasks WHERE status='todo' AND archived_at IS NULL")
    stale = [str(row["task_id"]) for row in conn.execute(
        f"SELECT DISTINCT task_id FROM task_blockage WHERE task_id NOT IN ({in_todo})"
    ).fetchall()]
    stale += [str(row["task_id"]) for row in conn.execute(
        f"SELECT DISTINCT task_id FROM task_starvation WHERE task_id NOT IN ({in_todo})"
    ).fetchall()]
    cur = conn.execute(
        f"DELETE FROM task_blockage WHERE task_id NOT IN ({in_todo})")
    removed = int(cur.rowcount or 0)
    cur = conn.execute(
        f"DELETE FROM task_starvation WHERE task_id NOT IN ({in_todo})")
    removed += int(cur.rowcount or 0)
    for task_id in set(stale):
        _resolve_escalations(conn, task_id)
    return removed


# ---------------------------------------------------------------------------
# Alerts (producer of mention/audit; HumanTodo escalation is #307)
# ---------------------------------------------------------------------------

def _role_enabled(conn: sqlite3.Connection, role: str | None) -> bool:
    if not role or role == "human":
        return False
    row = conn.execute("SELECT enabled FROM roles WHERE slug=?", (role,)).fetchone()
    return bool(row and row["enabled"])


def _is_participant(conn: sqlite3.Connection, task_id: str, role: str) -> bool:
    if conn.execute(
            "SELECT 1 FROM task_assignees WHERE task_id=? AND role_slug=? LIMIT 1",
            (task_id, role)).fetchone() is not None:
        return True
    row = conn.execute("SELECT assignee FROM tasks WHERE id=?", (task_id,)).fetchone()
    return bool(row and row["assignee"] == role)


def _child(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, title, type, status, parent_id, parent_step_id, "
        "parent_workflow_id, assignee, planner FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _parent_step_role(conn: sqlite3.Connection, child: dict) -> str | None:
    step_id = child.get("parent_step_id")
    if not step_id:
        return None
    wf_id = child.get("parent_workflow_id")
    if wf_id:
        row = conn.execute(
            "SELECT role_slug FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (wf_id, step_id)).fetchone()
    else:
        row = conn.execute(
            "SELECT ws.role_slug FROM workflow_steps ws "
            "JOIN workflows w ON w.id=ws.workflow_id "
            "WHERE w.task_id=? AND ws.step_id=? AND w.status='running' "
            "ORDER BY w.created_at DESC, w.rowid DESC LIMIT 1",
            (child.get("parent_id"), step_id)).fetchone()
    return row["role_slug"] if row is not None and row["role_slug"] else None


def alert_recipients(conn: sqlite3.Connection, child: dict) -> list[str]:
    """Visible alert recipients.

    Delegations keep the existing policy (PM/planner + parent step role, with
    parent assignee fallback). Other tasks use their own planner + assignee /
    assignees, so governance blockages are visible outside delegation too.
    """
    roles: list[str] = []
    is_delegation = (
        str(child.get("type") or "") == "delegation"
        and bool(child.get("parent_id")) and bool(child.get("parent_step_id")))
    if is_delegation:
        parent_id = child.get("parent_id")
        parent = conn.execute(
            "SELECT assignee, planner FROM tasks WHERE id=?", (parent_id,)).fetchone()
        planner = parent["planner"] if parent is not None else None
        if _role_enabled(conn, planner):
            roles.append(str(planner))
        elif _role_enabled(conn, "pm") and parent_id and _is_participant(conn, parent_id, "pm"):
            roles.append("pm")

        step_role = _parent_step_role(conn, child)
        if _role_enabled(conn, step_role):
            roles.append(str(step_role))

        if not roles and parent is not None and _role_enabled(conn, parent["assignee"]):
            roles.append(str(parent["assignee"]))
    else:
        task_id = child.get("id")
        if _role_enabled(conn, child.get("planner")):
            roles.append(str(child["planner"]))
        if _role_enabled(conn, child.get("assignee")):
            roles.append(str(child["assignee"]))
        if task_id:
            rows = conn.execute(
                "SELECT role_slug FROM task_assignees WHERE task_id=? "
                "ORDER BY role_slug", (task_id,)).fetchall()
            for row in rows:
                if _role_enabled(conn, row["role_slug"]):
                    roles.append(str(row["role_slug"]))

    out: list[str] = []
    for role in roles:
        if role and role not in out:
            out.append(role)
    return out


def render_claim_denial(facts: dict | None) -> str:
    """Human-readable sentence built from structured claim-denial facts.

    Shared with the HTTP adapter (it returns the same ``facts`` object); any
    surface that needs prose must use this function rather than parsing the
    reason string.
    """
    if not facts:
        return ""
    occupants = facts.get("occupants") or {}
    message = str(facts.get("message") or "").strip()
    summary = (
        f"[work_class={facts.get('work_class') or '-'} "
        f"pool={facts.get('pool_name') or facts.get('pool') or '-'} "
        f"current={facts.get('current')} limit={facts.get('limit')} "
        f"occupants(roles)={','.join(occupants.get('roles') or []) or '-'} "
        f"occupants(runtimes)={','.join(occupants.get('runtimes') or []) or '-'}]"
    )
    return f"{message} {summary}".strip() if message else summary


def _emit_mention(conn: sqlite3.Connection, child: dict, target: str,
                  message: str, *, is_delegation: bool = True) -> None:
    """在父任务（委派）或任务自身（普通任务）时间线写 system mention。"""
    task_id = (child.get("parent_id") if is_delegation
               else child.get("id"))
    ledger.emit(
        conn, "message.mention", task_id=task_id,
        workflow_id=(child.get("parent_workflow_id") if is_delegation else None),
        step_id=(child.get("parent_step_id") if is_delegation else None),
        actor_type="system", actor="system",
        payload={"target": target, "message": message,
                 "event": ("delegation_starved" if is_delegation
                           else "governance_blocked")},
        mirror_activity=True, activity_kind="mention",
        activity_role="system")


def maybe_alert(conn: sqlite3.Connection, task_id: str,
                now: str | None = None, *,
                blocker_fingerprint: str | None = None) -> bool:
    """超过阈值且原因 hash 变化时生成可见告警；同一 hash 不重复告警。"""
    rec = get(conn, task_id, blocker_fingerprint=blocker_fingerprint)
    if rec is None:
        return False
    current_hash = rec.get("reason_hash") or reason_hash(rec.get("reason"))
    if (rec.get("alert_state") == "alerted"
            and rec.get("last_alert_reason_hash") == current_hash):
        return False
    start = _parse(rec.get("first_seen_at"))
    stamp = _parse(now) or datetime.now(timezone.utc)
    if start is None:
        return False
    elapsed = max(0.0, (stamp - start).total_seconds())
    if elapsed < float(config.STARVATION_ALERT_SECONDS):
        return False

    child = _child(conn, task_id)
    if child is None:
        return False
    is_delegation = (
        str(child.get("type") or "") == "delegation"
        and bool(child.get("parent_id")) and bool(child.get("parent_step_id")))
    recipients = alert_recipients(conn, child)
    if not recipients:
        return False

    reason = rec.get("reason") or "blocked by governance"
    # #306: the alert renders the structured claim denial stored from the gate.
    # Both surfaces (HTTP 409 and this alert) read the same facts object.
    facts = rec.get("gate_facts")
    denial_text = render_claim_denial(facts) or reason
    failure_class = rec.get("last_failure_class")
    log_tail_ref = rec.get("failure_log_tail_ref")
    step = child.get("parent_step_id")
    suffix = ""
    if failure_class:
        suffix = f"；最近一次运行失败：{failure_class}"
    if is_delegation:
        message = (
            f"[委派被治理阻塞] 子任务 {task_id}《{child.get('title') or ''}》"
            f"已阻塞约 {int(elapsed)} 秒，父步骤 {step} 正在等待。"
            f"原因：{denial_text}{suffix}。请检查并发/预算/冻结闸门，必要时调整任务优先级。")
    else:
        message = (
            f"[任务被治理阻塞] 任务 {task_id}《{child.get('title') or ''}》"
            f"已阻塞约 {int(elapsed)} 秒，尚未派发。"
            f"原因：{denial_text}{suffix}。请检查并发/预算/冻结闸门，必要时调整任务优先级。")
    for role in recipients:
        _emit_mention(conn, child, role, message, is_delegation=is_delegation)
    ledger.emit_audit(
        conn, role_slug=None, task_id=task_id,
        action=("delegation.starved" if is_delegation else "task.starved"),
        payload=jdumps({
            "reason": reason,
            "reason_hash": current_hash,
            "blocked_seconds": int(elapsed),
            "step_id": step,
            "alerted_roles": recipients,
            "failure_class": failure_class,
            "failure_log_tail_ref": log_tail_ref,
            "claim_denial": facts,
        }))
    stamp_iso = stamp.isoformat()
    fingerprint = rec.get("blocker_fingerprint") or DEFAULT_FINGERPRINT
    canonical = conn.execute(
        "SELECT 1 FROM task_blockage WHERE task_id=? AND blocker_fingerprint=?",
        (task_id, fingerprint)).fetchone()
    if canonical is not None:
        conn.execute(
            "UPDATE task_blockage SET alert_state='alerted', alerted_at=?, "
            "last_alert_reason_hash=? WHERE task_id=? AND blocker_fingerprint=?",
            (stamp_iso, current_hash, task_id, fingerprint))
    # Legacy mirrored row keeps the old alert marker for old readers.
    conn.execute(
        "UPDATE task_starvation SET alerted_at=? WHERE task_id=?",
        (stamp_iso, task_id))
    # #307: the alert also owns the single human escalation for this blocker.
    # A changed reason refreshes the same open todo instead of creating a
    # second card; the todo key is the blocker, not this tick's mention.
    from . import blocker_escalation  # lazy: avoids an import cycle

    blocker_escalation.escalate_from_record(
        conn, task_id, get(conn, task_id, blocker_fingerprint=fingerprint),
        now=stamp_iso)
    return True


def alert(conn: sqlite3.Connection, task_id: str, now: str | None = None, *,
          blocker_fingerprint: str | None = None) -> bool:
    """Alias for :func:`maybe_alert` (blockage alert decision)."""
    return maybe_alert(conn, task_id, now,
                       blocker_fingerprint=blocker_fingerprint)


def escalate(conn: sqlite3.Connection, task_id: str, **kwargs) -> dict:
    """Create or join the one human escalation for this blocker (#307).

    Thin delegate to :mod:`services.blocker_escalation`; the blockage record
    module remains the named home of ``observe`` / ``escalate`` / ``clear``.
    """
    from . import blocker_escalation  # lazy: avoids an import cycle

    return blocker_escalation.escalate(conn, task_id, **kwargs)
