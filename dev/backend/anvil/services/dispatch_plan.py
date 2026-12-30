"""Read-only dispatch plan -> single-transaction commit kernel (#478).

The scheduler no longer discovers and dispatches Slice-by-Slice with inline
writes.  :func:`build_plan` takes one batch-loaded snapshot of the Work Item
Graph (canonical Slices, explicit edges, active runs/slices, roles/limits,
waits, leases and policy history), derives deterministic dispatch decisions and
per-item ``Blocked(reason)`` explanations, and allocates role/runtime/system
capacity.  It never writes or commits.

:func:`commit_plan` applies a plan inside one savepoint/transaction: CAS
``pending -> running``, lease/fence acquisition, run creation through the
caller-provided starter, activity/events and deferred audit rows.  Replaying
the same plan or racing another committer is idempotent: a Slice that is no
longer pending is skipped without creating a second Attempt or lease.

Modes (``ANVIL_SCHEDULER_DISPATCH_MODE``):

``plan`` (default)
    Plan then commit; the old inline dispatcher is bypassed.
``shadow``
    The old dispatcher performs the actual work while the new planner runs
    read-only on the same snapshot; ``compare_decisions`` records every
    difference to the audit log for the zero-diff rollout gate.
``legacy`` / ``ANVIL_SCHEDULER_PLAN_COMMIT=0``
    Rollback switch that restores the inline dispatcher.
"""
from __future__ import annotations

import contextvars
import inspect
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .. import config, run_status
from ..status_vocab import STEP_DONE_STATUSES
from ..util import ConflictError, jdumps, jloads, now_iso, parse_utc
from .definition_contract import effective_authority
from . import leases, ledger, readiness, wait_catalog, work_item_graph, workflow_state

MODE_PLAN = "plan"
MODE_SHADOW = "shadow"
MODE_LEGACY = "legacy"
MODES: tuple[str, ...] = (MODE_PLAN, MODE_SHADOW, MODE_LEGACY)

ACTION_DISPATCH = "dispatch"
ACTION_DEFER = "defer"
ACTION_WAITING_HUMAN = "waiting_human"
ACTION_FAIL = "fail"
ACTION_SKIP = "skip"

AUDIT_SHADOW = "scheduler.dispatch.shadow"
AUDIT_SHADOW_DIFF = "scheduler.dispatch.shadow_diff"

_SYSTEM_DEFAULT = 6
_RUNTIME_DEFAULT = 4
_RESERVE_DEFAULT = 1

_PLAN_COMMIT_DEPTH: contextvars.ContextVar[int] = contextvars.ContextVar(
    "anvil_dispatch_plan_commit_depth", default=0)


def in_plan_commit() -> bool:
    """True while commit_plan is applying a plan (nested starters must not commit)."""
    return _PLAN_COMMIT_DEPTH.get() > 0

def dispatch_mode() -> str:
    """Effective dispatch mode (rollback switch wins over mode string)."""
    if not bool(getattr(config, "SCHEDULER_PLAN_COMMIT_ENABLED", True)):
        return MODE_LEGACY
    raw = str(getattr(config, "SCHEDULER_DISPATCH_MODE", MODE_PLAN)
              or MODE_PLAN).strip().lower()
    return raw if raw in MODES else MODE_PLAN


# ---------------------------------------------------------------------------
# Small normalization helpers
# ---------------------------------------------------------------------------


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return [text]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item or "").strip()]
    return []


def _as_dict(value: object) -> dict:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_step_row(row: Mapping | None) -> dict:
    """Parse a legacy ``workflow_steps`` row into the service step shape."""
    if not row:
        return {}
    d = dict(row)
    d["depends_on"] = _as_list(d.get("depends_on_json"))
    d["acceptance"] = _as_list(d.get("acceptance_json"))
    d["gate"] = bool(d.get("gate"))
    d["kind"] = d.get("kind") or "task"
    d["verifier_role"] = d.get("reviewer")
    d["loop_item_id"] = d.get("loop_id")
    d["logical_step_id"] = d.get("body_step_id")
    d["on_reject"] = _as_list(d.get("on_reject_json"))
    d["max_rework"] = _int(d.get("max_rework"), 0)
    d["rework_count"] = _int(d.get("rework_count"), 0)
    d["reversible"] = bool(d.get("reversible", 1))
    d["evidence_required"] = bool(d.get("evidence_required"))
    d["evidence"] = _as_list(d.get("evidence_json"))
    d["deliverables"] = _as_list(d.get("deliverables_json"))
    d["decision_options"] = _as_list(d.get("decision_options_json"))
    d["escalate"] = _as_list(d.get("escalate_json"))
    d["scope_paths"] = _as_list(d.get("scope_paths_json"))
    d["slice_spec"] = _as_dict(d.get("slice_spec_json")) or None
    d["cycle_spec"] = _as_dict(d.get("cycle_spec_json")) or None
    d["slice_lock"] = _as_dict(d.get("slice_lock_json")) or None
    d["slice_replan"] = _as_dict(d.get("slice_replan_json")) or None
    d["diff_stats"] = _as_dict(d.get("diff_stats_json"))
    d["artifact"] = _as_dict(d.get("artifact_json")) or None
    d["artifact_verification"] = _as_dict(d.get("artifact_verify_json")) or None
    d["workflow_id"] = d.get("workflow_id")
    d["step_id"] = str(d.get("step_id") or "")
    d["slice_id"] = d["step_id"]
    d["cycle_blocked_by"] = []
    spec = d.get("cycle_spec") or {}
    if isinstance(spec, dict):
        d["cycle_blocked_by"] = _as_list(spec.get("blocked_by"))
    return d


def _slice_to_step_payload(row: Mapping, legacy: Mapping | None) -> dict:
    """Canonical ``workflow_slices`` row -> execution step payload (overlay)."""
    step = _parse_step_row(dict(legacy) if legacy else None)
    data = dict(row)
    sid = str(data.get("slice_id") or "")
    step_id = sid
    slice_kind = str(data.get("slice_kind") or step.get("slice_kind") or "flat")
    cycle_key = data.get("cycle_key")
    if cycle_key is None and step.get("cycle_key"):
        cycle_key = step.get("cycle_key")
    if cycle_key is None and slice_kind in ("flat", "decision_gate", "split_plan"):
        # Legacy flat rows used their own id as a synthetic cycle label.
        cycle_key = step.get("cycle_key") or sid
    loop_id = data.get("loop_item_id") or step.get("loop_id")
    logical = data.get("logical_step_id") or step.get("body_step_id")
    step.update({
        "workflow_id": data.get("workflow_id") or step.get("workflow_id"),
        "step_id": step_id,
        "slice_id": sid,
        "title": data.get("title") or step.get("title") or sid,
        "role_slug": data.get("role_slug") or step.get("role_slug") or "",
        "status": data.get("status") or step.get("status") or "pending",
        "kind": data.get("kind") or step.get("kind") or "task",
        "gate": bool(data.get("gate")),
        "decision_authority": data.get("decision_authority")
        or step.get("decision_authority") or "",
        "depends_on": _as_list(data.get("depends_on_json")),
        "acceptance": _as_list(data.get("acceptance_json")),
        "cycle_id": data.get("cycle_id"),
        "cycle_key": cycle_key,
        "loop_id": loop_id,
        "loop_item_id": loop_id,
        "body_step_id": logical,
        "logical_step_id": logical,
        "slice_kind": slice_kind,
        "slice_index": data.get("slice_index"),
        "is_entry_slice": bool(data.get("is_entry_slice")),
        "source_step_id": data.get("source_step_id") or step.get("source_step_id"),
        "parent_slice_id": data.get("parent_slice_id") or step.get("parent_slice_id"),
        "recovery_count": _int(data.get("recovery_count")),
        "nudge_count": _int(data.get("nudge_count")),
        "last_nudge_at": data.get("last_nudge_at"),
        "failure_reason": data.get("failure_reason"),
        "next_retry_at": data.get("next_retry_at"),
        "failure_note": data.get("failure_note"),
        "run_id": data.get("run_id"),
        "lease_id": data.get("lease_id"),
        "fence_token": _int(data.get("fence_token")),
        "on_reject": _as_list(data.get("on_reject_json")),
        "max_rework": _int(data.get("max_rework"), 0),
        "rework_count": _int(data.get("rework_count"), 0),
        "contract": data.get("contract") or step.get("contract"),
        "instructions": (data.get("instructions")
                         if data.get("instructions") is not None
                         else step.get("instructions")),
        "evidence_required": bool(data.get("evidence_required")),
        "evidence": _as_list(data.get("evidence_json")),
        "deliverables": _as_list(data.get("deliverables_json")),
        "scope_paths": _as_list(data.get("scope_paths_json")),
        "artifact": _as_dict(data.get("artifact_json")) or None,
        "artifact_verification": _as_dict(data.get("artifact_verify_json")) or None,
        "slice_spec": _as_dict(data.get("slice_spec_json")) or None,
        "cycle_spec": _as_dict(data.get("cycle_spec_json")) or None,
        "slice_lock": _as_dict(data.get("slice_lock_json")) or None,
        "slice_replan": _as_dict(data.get("slice_replan_json")) or None,
        "diff_stats": _as_dict(data.get("diff_stats_json")),
        "stage": data.get("stage") if data.get("stage") is not None else step.get("stage"),
        "reviewer": data.get("reviewer") or data.get("verifier_role")
        or step.get("reviewer"),
        "verifier_role": data.get("verifier_role") or data.get("reviewer")
        or step.get("verifier_role"),
        "risk_level": data.get("risk_level") or step.get("risk_level"),
        "reversible": data.get("reversible") if data.get("reversible") is not None
        else step.get("reversible", 1),
        "escalate": _as_list(data.get("escalate_json")),
        "decision_options": _as_list(data.get("decision_options_json")),
        "decision_question": data.get("decision_question")
        if data.get("decision_question") is not None
        else step.get("decision_question"),
        "subagent_hint": bool(data.get("subagent_hint")),
        "summary": data.get("summary") if data.get("summary") is not None
        else step.get("summary"),
        "submitted_at": data.get("submitted_at") or step.get("submitted_at"),
        "started_at": data.get("started_at") or step.get("started_at"),
        "ended_at": data.get("ended_at") or step.get("ended_at"),
        "feedback": data.get("feedback") if data.get("feedback") is not None
        else step.get("feedback"),
        "cycle_blocked_by": _as_list(data.get("cycle_blocked_by_json")),
        "definition_depends_on_json": data.get("definition_depends_on_json"),
    })
    return step


def _step_to_unit(step: Mapping, index: int) -> dict:
    """Build a readiness/DispatchPlan unit from a parsed step payload."""
    sid = str(step.get("slice_id") or step.get("step_id") or "")
    authority = effective_authority(step)
    loop_key = str(step.get("loop_item_id") or step.get("loop_id")
                   or step.get("loop_header_id") or "").strip() or None
    cycle_key = step.get("cycle_key")
    return {
        "slice_id": sid,
        "step_id": sid,
        "title": step.get("title") or sid,
        "role_slug": step.get("role_slug") or step.get("role") or "",
        "role": step.get("role_slug") or step.get("role") or "",
        "status": str(step.get("status") or "pending"),
        "kind": str(step.get("kind") or "task"),
        "gate": bool(step.get("gate")),
        "decision_authority": authority,
        "depends_on": _as_list(step.get("depends_on")),
        "cycle_id": step.get("cycle_id"),
        "cycle_key": cycle_key,
        "loop_item_id": loop_key,
        "loop_key": loop_key,
        "logical_step_id": step.get("logical_step_id") or step.get("body_step_id"),
        "slice_kind": str(step.get("slice_kind") or "plain"),
        "slice_index": step.get("slice_index"),
        "cycle_blocked_by": _as_list(step.get("cycle_blocked_by")),
        "recovery_count": _int(step.get("recovery_count")),
        "failure_reason": step.get("failure_reason"),
        "next_retry_at": step.get("next_retry_at"),
        "awaiting_human": bool(step.get("awaiting_human")) or (
            str(step.get("kind") or "task") == "decision"
            and authority == "human"),
        "lease_id": step.get("lease_id"),
        "run_id": step.get("run_id"),
        "row_order": index,
        "step_payload": dict(step),
    }


# ---------------------------------------------------------------------------
# Batch snapshot loader (read-only; O(1) queries per workflow)
# ---------------------------------------------------------------------------


def _table_rows(conn: sqlite3.Connection, sql: str, params: tuple = (), *,
                strict: bool = False) -> list[dict]:
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        if strict:
            raise
        return []


def _load_capacity_inputs(conn: sqlite3.Connection, *, strict: bool) -> dict:
    # Read-only previews tolerate older databases. Commit must never mistake
    # an unreadable pool for an empty one, or a failed freeze read for "off".
    def rows(sql: str, params: tuple = ()) -> list[dict]:
        return _table_rows(conn, sql, params, strict=strict)

    roles: dict[str, dict] = {}
    for row in rows("SELECT slug, definition_json, enabled FROM roles"):
        definition = _as_dict(row.get("definition_json"))
        runtime = definition.get("runtime")
        runtime_id = (runtime.get("id") if isinstance(runtime, dict)
                      else runtime)
        concurrency = definition.get("concurrency") or {}
        try:
            raw_limit = concurrency.get("max_parallel")
        except AttributeError:
            raw_limit = None
        limit = 1 if raw_limit is None else max(0, _int(raw_limit, 1))
        roles[str(row["slug"])] = {
            "slug": str(row["slug"]),
            "definition": definition,
            "enabled": bool(row.get("enabled", 1)),
            "runtime_id": str(runtime_id) if runtime_id else None,
            # #467 user story 9: same-role capacity defaults to 1.
            "capacity": limit,
        }
    keys = (
        "freeze", "max_parallel_system", "max_parallel_runtime",
        "closeout_reserve_role", "closeout_reserve_runtime",
        "daily_token_budget", "communication_reserve",
    )
    marks = ",".join("?" for _ in keys)
    settings = rows(
        f"SELECT key, value FROM settings WHERE key IN ({marks})", keys)

    statuses = run_status.EXECUTING_RUN_STATUSES
    marks = ",".join("?" for _ in statuses)
    active_runs = rows(
        "SELECT id, role_slug, task_id, workflow_id, step_id, status, "
        "run_kind, origin, stage, started_at FROM runs "
        f"WHERE status IN ({marks}) ORDER BY started_at, id", statuses)

    # Resolve fallback per Slice, never for the entire database at once.
    active_slices = rows(
        "SELECT workflow_id, slice_id, run_id, role_slug, status "
        "FROM workflow_slices WHERE status IN ('running','submitted') "
        "UNION ALL "
        "SELECT workflow_id, step_id AS slice_id, run_id, role_slug, status "
        "FROM workflow_steps s WHERE status IN ('running','submitted') "
        "AND NOT EXISTS (SELECT 1 FROM workflow_slices c "
        "                WHERE c.workflow_id=s.workflow_id AND c.slice_id=s.step_id)")
    return {
        "roles": roles,
        "settings": {str(r["key"]): str(r["value"] or "") for r in settings},
        "active_runs": active_runs,
        "active_slices": active_slices,
    }


def _load_task_history(conn: sqlite3.Connection, task_id: str
                       ) -> dict[str, list[dict]]:
    """Latest 40 runs per role for the task (one query)."""
    sql = (
        "SELECT id, role_slug, task_id, status, failure_class, "
        "failure_log_tail_ref, recovery_exhausted, started_at, ended_at, "
        "origin "
        "FROM ("
        " SELECT id, role_slug, task_id, status, failure_class, "
        " failure_log_tail_ref, recovery_exhausted, started_at, ended_at, "
        " origin, "
        " ROW_NUMBER() OVER (PARTITION BY role_slug "
        "  ORDER BY COALESCE(ended_at, started_at) DESC, rowid DESC) AS rn "
        " FROM runs WHERE task_id=?"
        ") WHERE rn <= 40")
    try:
        rows = [dict(row) for row in conn.execute(sql, (task_id,)).fetchall()]
    except sqlite3.OperationalError:
        rows = _table_rows(
            conn,
            "SELECT id, role_slug, task_id, status, failure_class, "
            "failure_log_tail_ref, recovery_exhausted, started_at, ended_at, "
            "origin "
            "FROM runs WHERE task_id=? ORDER BY COALESCE(ended_at, started_at) "
            "DESC, rowid DESC", (task_id,))
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        role = str(row.get("role_slug") or "")
        bucket = grouped.setdefault(role, [])
        if len(bucket) < 40:
            bucket.append(row)
    return grouped


def _load_runtime_history(conn: sqlite3.Connection, roles: Mapping[str, dict],
                          runtime_id: str, now_dt: datetime) -> list[dict]:
    role_slugs = sorted(
        slug for slug, info in roles.items()
        if info.get("enabled", True) and info.get("runtime_id") == runtime_id)
    if not role_slugs:
        return []
    try:
        cooldown = float(getattr(config, "DISPATCH_QUOTA_COOLDOWN_SECONDS",
                                 1800.0) or 0.0)
    except (TypeError, ValueError):
        cooldown = 1800.0
    lookback = max(cooldown * 2, 3600.0)
    since = (now_dt.timestamp() - lookback)
    since_iso = datetime.fromtimestamp(since, tz=timezone.utc).isoformat()
    marks = ",".join("?" for _ in role_slugs)
    return _table_rows(
        conn,
        "SELECT id, status, failure_class, failure_log_tail_ref, "
        "recovery_exhausted, started_at, ended_at, role_slug, task_id "
        f"FROM runs WHERE role_slug IN ({marks}) "
        "AND COALESCE(ended_at, started_at) >= ? "
        "ORDER BY COALESCE(ended_at, started_at) DESC, rowid DESC LIMIT 200",
        (*role_slugs, since_iso))


def _load_deferred_events(conn: sqlite3.Connection, task_id: str
                          ) -> dict[str, dict]:
    sql = (
        "SELECT step_id, slice_id, payload_json FROM ("
        " SELECT step_id, slice_id, payload_json, "
        " ROW_NUMBER() OVER (PARTITION BY COALESCE(slice_id, step_id) "
        "  ORDER BY id DESC) AS rn "
        " FROM events WHERE event_type='dispatch.deferred' AND task_id=?"
        ") WHERE rn=1")
    try:
        rows = [dict(row) for row in conn.execute(sql, (task_id,)).fetchall()]
    except sqlite3.OperationalError:
        rows = _table_rows(
            conn,
            "SELECT step_id, slice_id, payload_json FROM events "
            "WHERE event_type='dispatch.deferred' AND task_id=? "
            "ORDER BY id DESC", (task_id,))
    out: dict[str, dict] = {}
    for row in rows:
        sid = str(row.get("slice_id") or row.get("step_id") or "")
        if sid and sid not in out:
            out[sid] = _as_dict(row.get("payload_json"))
    return out


def _load_dispatch_audits(conn: sqlite3.Connection, task_id: str
                          ) -> dict[tuple[str, str], str]:
    rows = _table_rows(
        conn,
        "SELECT action, role_slug, payload_json FROM ("
        " SELECT action, role_slug, payload_json, "
        " ROW_NUMBER() OVER (PARTITION BY action, COALESCE(role_slug, '') "
        "  ORDER BY id DESC) AS rn "
        " FROM audit WHERE task_id=? "
        " AND action IN ('dispatch.decision','dispatch.enforced')"
        ") WHERE rn=1", (task_id,))
    return {
        (str(row["action"]), str(row.get("role_slug") or "")):
            json.dumps(_as_dict(row.get("payload_json")), ensure_ascii=False,
                       sort_keys=True)
        for row in rows
    }


def _load_green_checks(conn: sqlite3.Connection, task_id: str
                       ) -> dict[str, list[str]]:
    rows = _table_rows(
        conn,
        "SELECT id, spec_json FROM sandbox_jobs WHERE task_id=? "
        "AND kind='check' AND status IN ('queued','running','waiting_approval')",
        (task_id,))
    out: dict[str, list[str]] = {}
    for row in rows:
        spec = _as_dict(row.get("spec_json"))
        ref = spec.get("green_ref")
        if not isinstance(ref, dict):
            continue
        key = str(ref.get("slice_key") or "")
        if not key:
            continue
        out.setdefault(key, []).append(str(row["id"]))
    return out


def _load_active_leases(conn: sqlite3.Connection, wid: str) -> dict[str, dict]:
    rows = _table_rows(
        conn,
        "SELECT id, resource_key, holder, expires_at, status FROM leases "
        "WHERE resource_type='step' AND status='active' "
        "AND resource_key LIKE ? ORDER BY id", (f"{wid}:%",))
    out: dict[str, dict] = {}
    current = now_iso()
    for row in rows:
        expires = row.get("expires_at")
        if expires and str(expires) <= current:
            continue
        out[str(row["resource_key"])] = row
    return out


def _cycle_order_from_rows(cycles: list[dict], slices: list[dict]) -> list[str]:
    order: list[str] = []
    for row in cycles:
        cid = str(row.get("cycle_id") or "")
        if cid and cid not in order:
            order.append(cid)
    for row in slices:
        cid = str(row.get("cycle_id") or "")
        if cid and cid not in order:
            order.append(cid)
    # Compatibility key form used by readiness cycle_order.
    keys = [str(row.get("cycle_key") or "") for row in cycles]
    keys = [key for key in keys if key]
    return keys or order


def load_snapshot(conn: sqlite3.Connection, wid: str, *,
                  now: datetime | str | None = None) -> dict:
    """Batch-load every fact the planner needs (read-only, constant queries)."""
    if isinstance(now, str):
        now_dt = parse_utc(now) or datetime.now(timezone.utc)
    elif now is None:
        now_dt = datetime.now(timezone.utc)
    else:
        now_dt = now
    wf_row = conn.execute(
        "SELECT w.*, s.version AS _schedule_version FROM workflows w "
        "LEFT JOIN workflow_schedule s ON s.workflow_id=w.id WHERE w.id=?",
        (wid,)).fetchone()
    if wf_row is None:
        raise LookupError(f"workflow not found: {wid}")
    wf = dict(wf_row)
    schedule_version = wf.pop("_schedule_version")
    task_id = str(wf.get("task_id") or "")
    task_row = None
    if task_id:
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    task = dict(task_row) if task_row is not None else None
    step_rows = _table_rows(
        conn, "SELECT * FROM workflow_steps WHERE workflow_id=? ORDER BY rowid",
        (wid,))
    slice_rows = _table_rows(
        conn, "SELECT * FROM workflow_slices WHERE workflow_id=? ORDER BY rowid",
        (wid,))
    cycle_rows = _table_rows(
        conn,
        "SELECT cycle_id, cycle_key, loop_item_id, blocked_by_json, state "
        "FROM cycles WHERE workflow_id=? ORDER BY rowid", (wid,))

    steps_by_id = {str(row.get("step_id") or ""): row for row in step_rows}
    # Dispatch follows canonical insertion order, then unmatched old Steps.
    # Prompts retain Step order (including headers), then Slice-only work.
    payloads: dict[str, dict] = {}
    for row in slice_rows:
        sid = str(row.get("slice_id") or "")
        if not sid or sid in payloads or row.get("slice_kind") == "loop_header":
            continue
        payloads[sid] = _slice_to_step_payload(row, steps_by_id.get(sid))
        payloads[sid]["workflow_id"] = wid

    parsed_steps = []
    for row in step_rows:
        sid = str(row.get("step_id") or "")
        parsed = payloads.get(sid)
        if parsed is None:
            parsed = _parse_step_row(row)
            parsed["workflow_id"] = wid
            if row.get("slice_kind") != "loop_header" and (sid or not slice_rows):
                if not slice_rows and parsed.get("cycle_blocked_by"):
                    from ..db.v18x_expand import _hid
                    parsed["cycle_blocked_by"] = [
                        _hid("cyc_", wid, parsed.get("loop_id") or "", str(key))
                        for key in parsed["cycle_blocked_by"]]
                payloads[sid] = parsed
        parsed_steps.append(parsed)
    parsed_steps.extend(p for sid, p in payloads.items() if sid not in steps_by_id)
    units = [_step_to_unit(payload, i) for i, payload in enumerate(payloads.values())]
    wf_payload = dict(wf)
    wf_payload["id"] = wid
    wf_payload["task_id"] = task_id
    wf_payload["definition"] = _as_dict(wf.get("definition_json"))
    wf_payload["steps"] = parsed_steps

    tasks_history = _load_task_history(conn, task_id) if task_id else {}
    capacity_inputs = _load_capacity_inputs(conn, strict=False)
    roles = capacity_inputs["roles"]
    try:
        from . import dispatch_policy
        circuit_resets = dispatch_policy.load_circuit_resets(conn)
        runtime_incidents = dispatch_policy.load_runtime_incidents(conn)
    except Exception:  # noqa: BLE001 - policy tables may be absent in old DBs
        circuit_resets, runtime_incidents = {}, {}
    runtime_history: dict[str, list[dict]] = {}
    for info in roles.values():
        rid = info.get("runtime_id")
        if rid and rid not in runtime_history:
            runtime_history[rid] = _load_runtime_history(
                conn, roles, rid, now_dt)
    graph = None
    try:
        graph = work_item_graph.load_graph(conn, wid)
    except Exception:  # noqa: BLE001 - legacy DBs may predate the table
        graph = None
    return {
        "workflow_id": wid,
        "workflow": wf_payload,
        "workflow_row": wf,
        "schedule_version": schedule_version,
        "task": task,
        "steps_by_id": steps_by_id,
        "step_rows": step_rows,
        "slice_rows": slice_rows,
        "cycle_rows": cycle_rows,
        "cycle_order": _cycle_order_from_rows(cycle_rows, slice_rows),
        "units": units,
        "graph": graph,
        **capacity_inputs,
        "task_history": tasks_history,
        "runtime_history": runtime_history,
        "circuit_resets": circuit_resets,
        "runtime_incidents": runtime_incidents,
        "pending_green": _load_green_checks(conn, task_id) if task_id else {},
        "active_leases": _load_active_leases(conn, wid),
        "deferred_events": _load_deferred_events(conn, task_id) if task_id else {},
        "dispatch_audits": (
            _load_dispatch_audits(conn, task_id) if task_id else {}),
        "now": now_dt,
    }


# ---------------------------------------------------------------------------
# Capacity / governance / policy helpers
# ---------------------------------------------------------------------------


def _limits(settings: Mapping[str, str]) -> dict:
    def _number(key: str, default: float) -> float:
        raw = settings.get(key)
        try:
            return float(raw) if raw not in (None, "") else default
        except (TypeError, ValueError):
            return default

    budget_raw = settings.get("daily_token_budget")
    budget = None
    if budget_raw not in (None, ""):
        try:
            budget = int(float(budget_raw))
        except (TypeError, ValueError):
            budget = None
    return {
        "system": int(_number("max_parallel_system", _SYSTEM_DEFAULT)),
        "runtime": int(_number("max_parallel_runtime", _RUNTIME_DEFAULT)),
        "closeout_reserve_role": int(_number(
            "closeout_reserve_role", _RESERVE_DEFAULT)),
        "closeout_reserve_runtime": int(_number(
            "closeout_reserve_runtime", _RESERVE_DEFAULT)),
        "communication_reserve": max(0, _int(settings.get("communication_reserve"))),
        "daily_token_budget": budget,
        "freeze": settings.get("freeze") == "1",
    }


def _token_for_active_run(row: Mapping) -> tuple:
    return ("run", str(row.get("id") or ""))


def _token_for_active_slice(row: Mapping) -> tuple:
    run_id = str(row.get("run_id") or "")
    if run_id:
        return ("run", run_id)
    return ("slice", str(row.get("workflow_id") or ""),
            str(row.get("slice_id") or ""))


def _build_capacity(snapshot: Mapping) -> dict:
    from . import governance

    roles = snapshot["roles"]
    runs = snapshot["active_runs"]
    wid = str(snapshot.get("workflow_id") or "")
    raw_active_slices = snapshot["active_slices"]
    run_ids = {str(row.get("id") or "") for row in runs}
    # Cross-workflow active Slices count only when backed by an active run row
    # (legacy fake starters without run rows must not change scheduling order).
    active_slices = [
        row for row in raw_active_slices
        if str(row.get("workflow_id") or "") == wid
        or str(row.get("run_id") or "") in run_ids
    ]
    limits = _limits(snapshot["settings"])
    reserve = limits["communication_reserve"]
    communication_by_runtime: Counter[str] = Counter()
    communication_total = 0
    role_tokens: dict[str, dict[tuple, dict]] = {}
    runtime_tokens: dict[str, dict[tuple, dict]] = {}
    system_tokens: dict[tuple, dict] = {}
    represented_runs: set[str] = set()

    for row in active_slices:
        role = str(row.get("role_slug") or "")
        token = _token_for_active_slice(row)
        if token[0] == "run":
            represented_runs.add(token[1])
        if role:
            role_tokens.setdefault(role, {})[token] = {
                "kind": "slice",
                "slice_id": row.get("slice_id"),
                "status": row.get("status"),
                "workflow_id": row.get("workflow_id"),
                "run_id": row.get("run_id"),
            }

    for row in runs:
        role = str(row.get("role_slug") or "")
        token = _token_for_active_run(row)
        if role:
            role_tokens.setdefault(role, {}).setdefault(token, {
                "kind": "run",
                "run_id": row.get("id"),
                "status": row.get("status"),
                "task_id": row.get("task_id"),
                "step_id": row.get("step_id"),
                "workflow_id": row.get("workflow_id"),
            })
        runtime_id = (roles.get(role) or {}).get("runtime_id")
        if reserve and governance.is_communication_run(row):
            communication_total += 1
            if runtime_id:
                communication_by_runtime[runtime_id] += 1
        if runtime_id:
            runtime_tokens.setdefault(runtime_id, {})[token] = {
                "run_id": row.get("id"), "role_slug": role}
        system_tokens[token] = {"run_id": row.get("id"), "role_slug": role}

    # Every planned Slice is execution work. Compute its effective ceilings
    # once for the snapshot, including runtimes that have no active runs yet.
    runtime_ids = {info["runtime_id"] for info in roles.values() if info.get("runtime_id")}
    return {
        "limits": limits,
        "system_limit": governance.execution_pool_limit(
            limits["system"], reserve, communication_total),
        "runtime_limits": {
            rid: governance.execution_pool_limit(
                limits["runtime"], reserve, communication_by_runtime[rid])
            for rid in runtime_ids
        },
        "roles": roles,
        "role_tokens": role_tokens,
        "runtime_tokens": runtime_tokens,
        "system_tokens": system_tokens,
        "active_runs": runs,
        "active_slices": active_slices,
        "active_run_ids": {str(row.get("id") or "") for row in runs},
    }


def _role_capacity(roles: Mapping[str, dict], role: str) -> int:
    info = roles.get(role)
    if info is None:
        return 1
    return max(0, _int(info.get("capacity"), 1))


def _runtime_id(roles: Mapping[str, dict], role: str) -> str | None:
    return (roles.get(role) or {}).get("runtime_id")


def _capacity_available(conn: sqlite3.Connection, snap: Mapping,
                        actions: list[dict]) -> bool:
    """Recheck all planned starts together under the commit writer lock."""
    requested = Counter(str(a.get("role_slug") or "") for a in actions
                        if a.get("kind") == ACTION_DISPATCH)
    if not requested:
        return True
    # The workflow version cannot detect another workflow taking a slot.
    capacity = _build_capacity({
        "workflow_id": snap["workflow_id"],
        **_load_capacity_inputs(conn, strict=True),
    })
    limits, roles = capacity["limits"], capacity["roles"]
    system_used = len(capacity["system_tokens"])
    if limits["freeze"] or system_used + sum(requested.values()) > capacity["system_limit"]:
        return False
    runtimes: Counter[str] = Counter()
    for role, count in requested.items():
        runtime = _runtime_id(roles, role)
        role_used = len(capacity["role_tokens"].get(role, {}))
        if (not role or (role in snap["roles"] and role not in roles)
                or not roles.get(role, {}).get("enabled", True)
                or runtime != _runtime_id(snap["roles"], role)
                or role_used + count > _role_capacity(roles, role)):
            return False
        if runtime:
            runtimes[runtime] += count
    return all(len(capacity["runtime_tokens"].get(rid, {})) + count
               <= capacity["runtime_limits"][rid]
               for rid, count in runtimes.items())


def _denial_payload(*, work_class: str, pool: str, pool_name: str,
                    current: int | None, limit: int | None,
                    occupants: dict | None = None, detail: str | None = None
                    ) -> dict:
    message = detail or (
        f"{pool_name} concurrency limit {limit} reached "
        f"(work class {work_class}, current {current})")
    return {
        "work_class": work_class,
        "pool": pool,
        "pool_name": pool_name,
        "current": current,
        "limit": limit,
        "occupants": occupants or {"roles": [], "runtimes": []},
        "step_less_active": 0,
        "message": message,
    }


def _governance_denial(snapshot: Mapping, capacity: Mapping, role: str,
                       runtime_id: str | None, *,
                       daily_tokens_used: int | None = None) -> dict | None:
    limits = capacity["limits"]
    if limits.get("freeze"):
        return _denial_payload(
            work_class="execution", pool="freeze", pool_name="freeze",
            current=None, limit=None, detail="global freeze active")
    budget = limits.get("daily_token_budget")
    if budget is not None:
        if daily_tokens_used is None:
            try:
                from . import governance
                daily_tokens_used = governance.daily_tokens_used(
                    snapshot.get("_conn") or None)
            except Exception:  # noqa: BLE001
                daily_tokens_used = 0
        if daily_tokens_used >= budget:
            message = f"daily token budget {budget} exhausted"
            return _denial_payload(
                work_class="execution", pool="budget",
                pool_name="daily_token_budget", current=daily_tokens_used,
                limit=budget, detail=message)
    return None


def _dispatch_policy_decision(snapshot: Mapping, capacity: Mapping,
                              role: str, *, now_dt: datetime):
    from . import dispatch_policy
    task = snapshot.get("task")
    if task is None:
        return None
    runtime_id = _runtime_id(snapshot["roles"], role)
    try:
        decision = dispatch_policy.evaluate(
            None, task, role, now=now_dt, runtime_id=runtime_id,
            run_history=snapshot["task_history"].get(role) or [],
            runtime_history=(
                snapshot["runtime_history"].get(runtime_id) or []
                if runtime_id else []),
            runtime_incident=(
                snapshot["runtime_incidents"].get(runtime_id)
                if runtime_id else None),
            circuit_resets=snapshot["circuit_resets"],
            audit=False)
    except Exception:  # noqa: BLE001 - policy lookup must not kill planning
        return None
    return decision


def _readiness_reason_for_policy(decision) -> str:
    from . import dispatch_policy
    outcome = str(getattr(decision, "outcome", ""))
    scope = getattr(decision, "scope", None)
    if outcome == dispatch_policy.OUTCOME_BACKOFF or (
            outcome == dispatch_policy.OUTCOME_CIRCUIT_OPEN
            and scope == dispatch_policy.SCOPE_TASK_ROLE):
        return readiness.RETRY_BACKOFF
    return readiness.RUNTIME_BUSY


def _policy_event_reason(decision) -> str:
    from . import dispatch_policy
    outcome = str(getattr(decision, "outcome", ""))
    scope = getattr(decision, "scope", None)
    if (outcome == dispatch_policy.OUTCOME_CIRCUIT_OPEN
            and scope == dispatch_policy.SCOPE_TASK_ROLE):
        return "task_circuit_open"
    return outcome


# ---------------------------------------------------------------------------
# Pure planning
# ---------------------------------------------------------------------------


def _priority_key(unit: Mapping, index: int) -> tuple:
    retrying = (0 if (
        _int(unit.get("recovery_count")) > 0
        or (unit.get("failure_reason") and unit.get("next_retry_at")))
        else 1)
    # Lane / Cycle order follows declaration/insertion order (cycles are
    # inserted in order, body Slices in lane order).  The final id makes ties
    # deterministic; fairness is preserved by allocating capacity across the
    # ordered candidates without role monopolisation.
    return (retrying, index, str(unit.get("slice_id") or ""))


def _legacy_reasons(unit: Mapping, verdict: Any, *, by_id: Mapping,
                    active_slices: list[dict], active_runs: list[dict],
                    wid: str, now_dt: datetime | None = None) -> list[str]:
    reasons: list[str] = []
    sid = str(unit.get("slice_id") or "")
    status = str(unit.get("status") or "pending")
    if status != "pending":
        return reasons
    next_retry = parse_utc(unit.get("next_retry_at"))
    now_dt = now_dt or datetime.now(timezone.utc)
    if next_retry is not None and next_retry > now_dt:
        reasons.append(f"retry_backoff_until={unit.get('next_retry_at')}")
    for dep in unit.get("depends_on") or []:
        dep = str(dep)
        up = by_id.get(dep)
        if up is None:
            reasons.append(f"dependency_missing={dep}")
        elif str(up.get("status") or "pending") not in STEP_DONE_STATUSES:
            reasons.append(f"dependency={dep}:{up.get('status')}")
    if isinstance(verdict, readiness.Blocked) and verdict.reason in (
            readiness.LANE_BARRIER, readiness.CYCLE_GATE,
            readiness.FAILED_DEPENDENCY, readiness.RETRY_BACKOFF):
        reason = f"{verdict.reason}={verdict.object_id or ''}"
        if not any(item.startswith(verdict.reason) for item in reasons):
            reasons.append(reason)
    elif isinstance(verdict, readiness.Blocked) \
            and verdict.reason == readiness.AWAITING_HUMAN:
        if not any(item.startswith("awaiting_human")
                   or item.startswith("human_authority_decision")
                   for item in reasons):
            reasons.append(f"awaiting_human={verdict.detail}")
    role = str(unit.get("role") or unit.get("role_slug") or "")
    if role:
        for row in active_slices:
            if (str(row.get("role_slug") or "") == role
                    and str(row.get("workflow_id") or "") == wid
                    and str(row.get("slice_id") or "") != sid):
                reasons.append(
                    f"role_busy_step={row.get('slice_id')}:{row.get('status')}")
                break
        # Active run detail (latest row deterministically by list order).
        for row in reversed(active_runs):
            if str(row.get("role_slug") or "") == role:
                reasons.append(
                    f"active_run={row.get('id')}:{row.get('status')}"
                    f":task={row.get('task_id') or '-'}"
                    f":step={row.get('step_id') or '-'}")
                break
    else:
        reasons.append("no_role")
    return reasons


def build_plan(conn: sqlite3.Connection, workflow_id: str, *,
               now: datetime | str | None = None,
               snapshot: Mapping | None = None,
               target_ids: set[str] | None = None) -> dict:
    """Build a deterministic, read-only dispatch plan for one workflow."""
    snap = dict(snapshot) if snapshot is not None else load_snapshot(
        conn, workflow_id, now=now)
    now_dt = snap.get("now") or datetime.now(timezone.utc)
    generated_at = now_dt.isoformat()
    wf = snap["workflow"]
    task = snap.get("task")
    units: list[dict] = snap["units"]
    by_unit = {u["slice_id"]: u for u in units}
    roles = snap["roles"]
    capacity = _build_capacity(snap)

    # Normalize with the explicit graph, then evaluate structural readiness
    # (capacity/resource guards are applied during allocation below).
    normalized = [readiness.normalize_unit(u) for u in units]
    graph = snap.get("graph")
    if graph and graph.get("available"):
        readiness._apply_explicit_graph(normalized, graph)
    pending_ids = [str(u["slice_id"]) for u in units
                   if str(u.get("status") or "pending") == "pending"]
    awaiting = wait_catalog.awaiting_human_step_ids(
        conn, workflow_id, pending_ids) if pending_ids else set()
    base_map = readiness.evaluate(
        normalized, now=now_dt,
        cycle_order=snap.get("cycle_order"),
        role_busy=set(), runtime_busy=set(), budget_blocked=set(),
        awaiting_human=awaiting, graph=graph)
    norm_by_id = {str(u["id"]): u for u in normalized}

    active_slices = capacity["active_slices"]
    active_runs = capacity["active_runs"]
    active_leases = snap["active_leases"]
    limits = capacity["limits"]
    role_tokens = capacity["role_tokens"]
    runtime_tokens = capacity["runtime_tokens"]
    system_tokens = capacity["system_tokens"]
    deferred_events = snap["deferred_events"]
    policies: dict[str, Any] = {}
    planned_role_tokens: dict[str, dict[tuple, dict]] = {
        role: dict(tokens) for role, tokens in role_tokens.items()}
    planned_runtime_tokens: dict[str, dict[tuple, dict]] = {
        rid: dict(tokens) for rid, tokens in runtime_tokens.items()}
    planned_system_tokens: dict[tuple, dict] = dict(system_tokens)
    daily_tokens_used: int | None = None

    if limits.get("daily_token_budget") is not None:
        try:
            from . import governance
            daily_tokens_used = governance.daily_tokens_used(conn)
        except Exception:  # noqa: BLE001
            daily_tokens_used = 0

    ordered = sorted(
        enumerate(units), key=lambda pair: _priority_key(pair[1], pair[0]))
    pending_items: list[dict] = []
    actions: list[dict] = []
    dispatches: list[dict] = []
    deferred: list[dict] = []
    decisions: dict[str, dict] = {}
    audits: list[dict] = []

    def base_reason(unit: Mapping, sid: str) -> tuple[list[str], dict | None, dict | None]:
        verdict = base_map.get(sid)
        reasons = _legacy_reasons(
            unit, verdict, by_id=norm_by_id, active_slices=active_slices,
            active_runs=active_runs, wid=workflow_id, now_dt=now_dt)
        blocked = None
        if isinstance(verdict, readiness.Blocked):
            blocked = verdict.as_dict()
        return reasons, blocked, verdict

    def make_item(unit: Mapping, *, action: str, ready: bool,
                  blocked: dict | None, reasons: list[str],
                  priority: int, extra: dict | None = None) -> dict:
        sid = str(unit["slice_id"])
        item = {
            "slice_id": sid,
            "step_id": sid,
            "workflow_id": workflow_id,
            "task_id": str(wf.get("task_id") or ""),
            "title": unit.get("title") or sid,
            "role_slug": unit.get("role_slug") or unit.get("role") or "",
            "status": unit.get("status") or "pending",
            "kind": unit.get("kind") or "task",
            "gate": bool(unit.get("gate")),
            "decision_authority": unit.get("decision_authority") or "",
            "cycle_id": unit.get("cycle_id"),
            "cycle_key": unit.get("cycle_key"),
            "loop_item_id": unit.get("loop_item_id"),
            "logical_step_id": unit.get("logical_step_id"),
            "slice_kind": unit.get("slice_kind"),
            "ready": bool(ready),
            "blocked_reason": (blocked or {}).get("reason") if blocked else None,
            "blocked": blocked,
            "reasons": list(reasons) if reasons else (["ready"] if ready else []),
            "action": action,
            "priority": priority,
        }
        if extra:
            item.update(extra)
        return item

    def defer_item(unit: Mapping, *, reason: str, blocked_reason: str | None,
                   object_id: str | None = None, detail: str = "",
                   evidence: dict | None = None, reasons: list[str] | None = None,
                   priority: int = 0, event: dict | None = None,
                   field_updates: dict | None = None,
                   extra: dict | None = None) -> dict:
        sid = str(unit["slice_id"])
        blocked = None
        if blocked_reason:
            blocked = readiness.Blocked(
                blocked_reason, object_id=object_id, detail=detail,
                evidence=dict(evidence or {})).as_dict()
        item = make_item(
            unit, action=ACTION_DEFER, ready=False, blocked=blocked,
            reasons=list(reasons or []), priority=priority, extra=extra)
        item["decision_reason"] = reason
        pending_items.append(item)
        decisions[sid] = {
            "slice_id": sid, "action": ACTION_DEFER,
            "reason": reason, "blocked_reason": blocked_reason,
        }
        action = {
            "kind": ACTION_DEFER,
            "slice_id": sid,
            "step_id": sid,
            "reason": reason,
            "blocked_reason": blocked_reason,
            "object_id": object_id,
            "detail": detail,
        }
        if event is not None:
            deferred.append({"slice_id": sid, **event})
            action["event"] = event
        if field_updates:
            action["field_updates"] = dict(field_updates)
        actions.append(action)
        return item

    for original_index, unit in ordered:
        sid = str(unit["slice_id"])
        # Retain the full dependency graph, but never allocate capacity or
        # produce actions for unrelated work during targeted recovery.
        if target_ids is not None and sid not in target_ids:
            continue
        if str(unit.get("status") or "pending") != "pending":
            continue
        priority = _priority_key(unit, original_index)
        reasons, blocked, verdict = base_reason(unit, sid)
        human_decision = (
            str(unit.get("kind") or "task") == "decision"
            and str(unit.get("decision_authority") or "") == "human")
        if isinstance(verdict, readiness.Blocked):
            if not (human_decision
                    and verdict.reason == readiness.AWAITING_HUMAN):
                defer_item(
                    unit, reason=verdict.reason,
                    blocked_reason=verdict.reason,
                    object_id=verdict.object_id, detail=verdict.detail,
                    evidence=verdict.evidence, reasons=reasons,
                    priority=priority)
                continue

        # Decision slices wait for pending green check jobs before dispatch.
        if str(unit.get("kind") or "task") == "decision":
            slice_cycle = str(
                (unit.get("step_payload") or {}).get("cycle_key")
                or unit.get("cycle_key") or "")
            pending_jobs = list(snap["pending_green"].get(slice_cycle, []))
            if pending_jobs:
                payload = {"reason": "green_checks_pending",
                           "jobs": pending_jobs}
                defer_item(
                    unit, reason="green_checks_pending",
                    blocked_reason=readiness.DEPENDENCY,
                    object_id=pending_jobs[0],
                    detail="green_checks_pending", evidence={"jobs": pending_jobs},
                    reasons=reasons, priority=priority, event=payload)
                continue

        # Human-authority decision opens a packet for the human instead of
        # starting an AI run.
        if human_decision:
            item = make_item(
                unit, action=ACTION_WAITING_HUMAN, ready=False,
                blocked=readiness.Blocked(
                    readiness.AWAITING_HUMAN, object_id=sid,
                    detail="human_authority_decision=awaiting_human").as_dict(),
                reasons=reasons, priority=priority)
            pending_items.append(item)
            decisions[sid] = {
                "slice_id": sid, "action": ACTION_WAITING_HUMAN,
                "reason": "human_authority_decision",
                "blocked_reason": readiness.AWAITING_HUMAN,
            }
            actions.append({
                "kind": ACTION_WAITING_HUMAN, "slice_id": sid,
                "step_id": sid, "reason": "human_authority_decision"})
            continue

        role = str(unit.get("role_slug") or unit.get("role") or "")
        if not role:
            defer_item(
                unit, reason="no_role", blocked_reason=readiness.ROLE_BUSY,
                object_id="", detail="no_role", reasons=reasons,
                priority=priority)
            continue
        role_info = roles.get(role)
        if role_info is not None and not role_info.get("enabled", True):
            item = make_item(
                unit, action=ACTION_FAIL, ready=False, blocked=None,
                reasons=reasons, priority=priority)
            pending_items.append(item)
            decisions[sid] = {
                "slice_id": sid, "action": ACTION_FAIL,
                "reason": "role_unavailable", "blocked_reason": None,
            }
            actions.append({
                "kind": ACTION_FAIL, "slice_id": sid, "step_id": sid,
                "reason": "role_unavailable", "role_slug": role})
            continue

        # Role capacity (default 1, explicit concurrency.max_parallel).
        role_limit = _role_capacity(roles, role)
        role_used = len(planned_role_tokens.get(role, {}))
        if role_used >= role_limit:
            defer_item(
                unit, reason="role_busy", blocked_reason=readiness.ROLE_BUSY,
                object_id=role, detail=f"role_capacity={role_used}/{role_limit}",
                evidence={"role": role, "limit": role_limit,
                          "used": role_used, "pool": "role"},
                reasons=reasons, priority=priority,
                extra={"resource": {"role": role, "limit": role_limit,
                                    "used": role_used}})
            continue

        # Runtime environment guard (sandbox/canary).
        try:
            from . import sandbox as sandbox_service
            runtime_ready, runtime_reason = sandbox_service.runtime_dispatch_guard(
                conn, role_slug=role, task=dict(task) if task else None)
        except Exception as exc:  # noqa: BLE001 - guard failure fails closed
            runtime_ready, runtime_reason = False, str(exc)
        if not runtime_ready:
            defer_item(
                unit, reason="runtime_unavailable",
                blocked_reason=readiness.RUNTIME_BUSY, object_id=role,
                detail=runtime_reason, reasons=reasons, priority=priority,
                event={"role": role, "reason": "runtime_unavailable",
                       "detail": runtime_reason},
                field_updates={"failure_reason": runtime_reason})
            continue

        # Governance freeze / daily budget.
        runtime_id = _runtime_id(roles, role)
        denial = _governance_denial(
            {**snap, "_conn": conn}, capacity, role, runtime_id,
            daily_tokens_used=daily_tokens_used)
        if denial is not None:
            pool = denial.get("pool")
            reason = (readiness.BUDGET if pool == "budget"
                      else readiness.RUNTIME_BUSY)
            facts = denial
            payload = {
                "role": role, "reason": "governance_denied",
                "detail": facts.get("message") or facts.get("detail") or "",
                "blocked_by": "governance", "claim_denial": facts,
            }
            defer_item(
                unit, reason="governance_denied", blocked_reason=reason,
                object_id=facts.get("pool_name") or pool,
                detail=payload["detail"], evidence=facts,
                reasons=reasons, priority=priority, event=payload,
                extra={"governance": facts})
            continue

        # Dispatch policy (runtime quota/transient failure circuits).
        decision = policies.get(role)
        if role not in policies:
            decision = _dispatch_policy_decision(
                snap, capacity, role, now_dt=now_dt)
            policies[role] = decision
        if decision is not None:
            from . import dispatch_policy
            facts = {k: v for k, v in decision.as_dict().items()
                     if k != "observed_at"}
            if dispatch_policy.should_block(decision):
                event_reason = _policy_event_reason(decision)
                reason = _readiness_reason_for_policy(decision)
                payload = {
                    "role": role,
                    "reason": event_reason,
                    "scope": decision.scope,
                    "detail": decision.reason,
                    "runtime_id": decision.runtime_id,
                    "backoff_until": decision.backoff_until,
                    "dispatch_policy": facts,
                }
                audits.append({
                    "action": "dispatch.decision",
                    "role_slug": role,
                    "task_id": str(wf.get("task_id") or "") or None,
                    "payload": dispatch_policy._audit_payload(decision),
                    "now": decision.observed_at or now_iso(),
                })
                audits.append({
                    "action": "dispatch.enforced",
                    "role_slug": role,
                    "task_id": str(wf.get("task_id") or "") or None,
                    "payload": dispatch_policy._audit_payload(
                        decision, surface="workflow_step"),
                    "now": decision.observed_at or now_iso(),
                })
                defer_item(
                    unit, reason=event_reason, blocked_reason=reason,
                    object_id=role, detail=decision.reason,
                    evidence={"dispatch_policy": facts, "scope": decision.scope},
                    reasons=reasons, priority=priority, event=payload,
                    extra={"dispatch_policy": facts})
                continue

        # Existing active step lease blocks until released/expired.
        lease = active_leases.get(f"{workflow_id}:{sid}")
        if lease is not None:
            reasons = list(reasons)
            reasons.append(
                f"lease_held={lease.get('id')}:holder={lease.get('holder') or '-'}"
                f":expires={lease.get('expires_at')}")
            defer_item(
                unit, reason="lease_held",
                blocked_reason=readiness.RUNTIME_BUSY, object_id=lease.get("id"),
                detail="lease_held", reasons=reasons, priority=priority,
                extra={"lease": lease})
            continue

        # Runtime / system pool capacity allocation.
        if runtime_id:
            rt_limit = capacity["runtime_limits"][runtime_id]
            rt_used = len(planned_runtime_tokens.get(runtime_id, {}))
            if rt_used >= rt_limit:
                defer_item(
                    unit, reason="runtime_busy",
                    blocked_reason=readiness.RUNTIME_BUSY,
                    object_id=runtime_id,
                    detail=f"runtime_capacity={rt_used}/{rt_limit}",
                    evidence={"runtime_id": runtime_id, "limit": rt_limit,
                              "used": rt_used, "pool": "runtime"},
                    reasons=reasons, priority=priority)
                continue
        system_limit = capacity["system_limit"]
        system_used = len(planned_system_tokens)
        if system_used >= system_limit:
            defer_item(
                unit, reason="runtime_busy",
                blocked_reason=readiness.RUNTIME_BUSY, object_id="system",
                detail=f"system_capacity={system_used}/{system_limit}",
                evidence={"limit": system_limit, "used": system_used,
                          "pool": "system"},
                reasons=reasons, priority=priority)
            continue

        # #504 read-only Context Preflight: never allocate capacity or create
        # a doomed run when required context/evidence is missing. Repair is
        # owned by the remediation layer; the actual packet build stays the
        # fail-closed last line.
        from . import context_preflight
        pf = context_preflight.preflight_step(
            conn, workflow_id, unit,
            task_id=str(wf.get("task_id") or "") or None,
            role_slug=role, stage="work")
        if context_preflight.should_intercept(pf):
            defer_item(
                unit, reason="context_preflight_missing",
                blocked_reason=None, object_id=sid,
                detail=",".join(pf.get("missing_blocks") or [])
                or str(pf.get("strategy") or "missing_required"),
                reasons=["context_preflight_missing"], priority=priority,
                extra={"preflight": pf})
            continue

        # Allocate capacity and emit a dispatch item.
        role_slot = role_used + 1
        runtime_slot = (
            len(planned_runtime_tokens.get(runtime_id, {})) + 1
            if runtime_id else None)
        system_slot = system_used + 1
        token = ("plan", sid)
        planned_role_tokens.setdefault(role, {})[token] = {
            "slice_id": sid, "status": "planned"}
        if runtime_id:
            planned_runtime_tokens.setdefault(runtime_id, {})[token] = {
                "slice_id": sid, "status": "planned"}
        planned_system_tokens[token] = {"slice_id": sid, "status": "planned"}
        resource = {
            "role": role,
            "capacity_slot": role_slot,
            "role_limit": role_limit,
            "runtime_id": runtime_id,
            "runtime_slot": runtime_slot,
            "system_slot": system_slot,
        }
        item = make_item(
            unit, action=ACTION_DISPATCH, ready=True, blocked=None,
            reasons=[], priority=priority,
            extra={"resource": resource,
                   "dispatch_order": len(dispatches) + 1})
        pending_items.append(item)
        dispatches.append({
            "slice_id": sid,
            "step_id": sid,
            "title": unit.get("title") or sid,
            "role_slug": role,
            "cycle_id": unit.get("cycle_id"),
            "cycle_key": unit.get("cycle_key"),
            "loop_item_id": unit.get("loop_item_id"),
            "logical_step_id": unit.get("logical_step_id"),
            "priority": list(priority),
            "resource": resource,
        })
        decisions[sid] = {
            "slice_id": sid, "action": ACTION_DISPATCH,
            "reason": "ready", "blocked_reason": None,
        }
        actions.append({
            "kind": ACTION_DISPATCH, "slice_id": sid, "step_id": sid,
            "role_slug": role, "resource": resource,
            "priority": list(priority)})

    blocked_items = [item for item in pending_items
                     if not item["ready"]]
    blocked_counts: dict[str, int] = {}
    for item in blocked_items:
        reason = item.get("blocked_reason")
        if reason:
            blocked_counts[reason] = blocked_counts.get(reason, 0) + 1
    resources = {
        "limits": {
            "system": limits.get("system"),
            "runtime": limits.get("runtime"),
            "role_default": 1,
            "daily_token_budget": limits.get("daily_token_budget"),
            "freeze": bool(limits.get("freeze")),
        },
        "roles": {
            role: {
                "limit": _role_capacity(roles, role),
                "used": len(planned_role_tokens.get(role, {})),
                "runtime_id": _runtime_id(roles, role),
            }
            for role in sorted(planned_role_tokens)
        },
        "runtimes": {
            rid: {
                "limit": capacity["runtime_limits"][rid],
                "used": len(tokens),
            }
            for rid, tokens in sorted(planned_runtime_tokens.items())
        },
        "system": {
            "limit": capacity["system_limit"],
            "used": len(planned_system_tokens),
        },
    }
    if limits["communication_reserve"]:
        resources["limits"]["communication_reserve"] = limits["communication_reserve"]
    plan = {
        "plan_version": 1,
        "workflow_id": workflow_id,
        "task_id": str(wf.get("task_id") or ""),
        "workflow_status": str(wf.get("status") or ""),
        "generated_at": generated_at,
        "mode": dispatch_mode(),
        "dispatches": dispatches,
        "pending": pending_items,
        "blocked": blocked_items,
        "actions": actions,
        "deferred": deferred,
        "decisions": decisions,
        "resources": resources,
        "summary": {
            "pending_count": len(pending_items),
            "dispatch_count": len(dispatches),
            "blocked_count": len(blocked_items),
            "waiting_human_count": sum(
                1 for item in pending_items
                if item["action"] == ACTION_WAITING_HUMAN),
            "failed_count": sum(
                1 for item in pending_items if item["action"] == ACTION_FAIL),
            "blocked_by_reason": blocked_counts,
        },
        "audits": audits,
        "check_green": snap["pending_green"],
        "active_leases": active_leases,
        "_snapshot": snap,
    }
    return plan


# ---------------------------------------------------------------------------
# Explain (read-only projection of a plan for API/CLI)
# ---------------------------------------------------------------------------


def explain(conn: sqlite3.Connection, workflow_id: str, *,
            now: datetime | str | None = None) -> dict:
    """Read-only explanation of every pending Slice and dispatch decision."""
    plan = build_plan(conn, workflow_id, now=now)
    if plan.get("workflow_status") != "running":
        return {
            "workflow_id": plan.get("workflow_id"),
            "task_id": plan.get("task_id"),
            "workflow_status": plan.get("workflow_status"),
            "mode": plan.get("mode"),
            "generated_at": plan.get("generated_at"),
            "pending": [], "dispatches": [], "blocked": [], "actions": [],
            "deferred": [], "resources": plan.get("resources") or {},
            "summary": plan.get("summary") or {},
            "note": "workflow is not running; advance will not dispatch",
        }
    public = {
        key: value for key, value in plan.items()
        if key not in ("_snapshot", "check_green", "active_leases", "audits")
    }
    public["pending"] = [
        {k: v for k, v in item.items()} for item in plan["pending"]
    ]
    public["dispatch_order"] = [d["slice_id"] for d in plan["dispatches"]]
    return public


# ---------------------------------------------------------------------------
# Commit (single transaction)
# ---------------------------------------------------------------------------


def _current_slice_status(conn: sqlite3.Connection, workflow_id: str,
                          slice_id: str) -> str | None:
    try:
        row = conn.execute(
            "SELECT status FROM workflow_slices WHERE workflow_id=? "
            "AND slice_id=?", (workflow_id, slice_id)).fetchone()
        if row is not None:
            return str(row["status"])
    except sqlite3.OperationalError:
        pass
    row = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (workflow_id, slice_id)).fetchone()
    return str(row["status"]) if row is not None else None


def _invoke_starter(starter: Callable | None, role: str, task_id: str,
                    prompt: str, step: Mapping) -> dict | None:
    if starter is None:
        return None
    try:
        sig = inspect.signature(starter)
        params = sig.parameters.values()
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        accepts_commit = accepts_kw or any(
            p.name == "commit" and p.kind in (
                inspect.Parameter.KEYWORD_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for p in params)
    except (TypeError, ValueError):
        accepts_commit = False
    if accepts_commit:
        return starter(role, task_id, prompt, dict(step), commit=False)
    return starter(role, task_id, prompt, dict(step))


def _emit_running_activity(conn: sqlite3.Connection, wf: Mapping,
                           step: Mapping, role: str, run_id: str | None) -> None:
    """Emit the step.running activity/event with canonical coordinates."""
    sid = str(step.get("slice_id") or step.get("step_id") or "")
    cycle_key = step.get("cycle_key")
    payload = {
        "slice_id": cycle_key,
        "title": step.get("title") or sid,
        "status": "running",
    }
    if _int(step.get("rework_count")) > 0:
        payload["rework_count"] = _int(step.get("rework_count"))
    payload["fence"] = _int(step.get("fence_token"))
    ledger.emit(
        conn, "step.running",
        task_id=wf.get("task_id"),
        workflow_id=wf.get("id"),
        execution_no=wf.get("execution_no"),
        step_id=sid,
        slice_key=step.get("cycle_key"),
        slice_id=sid,
        cycle_id=step.get("cycle_id"),
        loop_item_id=step.get("loop_item_id") or step.get("loop_id"),
        run_id=run_id,
        attempt_id=run_id,
        actor_type="role",
        actor=role,
        payload=payload,
        mirror_activity=True,
        activity_kind="step",
        activity_role=role,
        coords_resolved=True,
    )


def _emit_action_activity(conn: sqlite3.Connection, wf: Mapping,
                          step: Mapping, status: str, *,
                          summary: str | None = None,
                          role: str | None = None,
                          extra: dict | None = None,
                          run_id: str | None = None) -> None:
    sid = str(step.get("slice_id") or step.get("step_id") or "")
    payload = {
        "slice_id": step.get("cycle_key"),
        "title": step.get("title") or sid,
        "status": status,
    }
    if summary:
        payload["summary"] = summary
    if extra:
        payload.update(extra)
    ledger.emit(
        conn, f"step.{status}",
        task_id=wf.get("task_id"),
        workflow_id=wf.get("id"),
        execution_no=wf.get("execution_no"),
        step_id=sid,
        slice_key=step.get("cycle_key"),
        slice_id=sid,
        cycle_id=step.get("cycle_id"),
        loop_item_id=step.get("loop_item_id") or step.get("loop_id"),
        run_id=run_id or step.get("run_id"),
        attempt_id=(run_id or step.get("run_id")),
        actor_type="role" if role else "system",
        actor=role or "workflow",
        payload=payload,
        mirror_activity=True,
        activity_kind="step",
        activity_role=role or "workflow",
        coords_resolved=True,
    )


def commit_plan(conn: sqlite3.Connection, plan: Mapping, *,
                starter: Callable | None = None,
                commit: bool = True,
                now: datetime | str | None = None) -> dict:
    """Apply a plan in one transaction/savepoint; idempotent on replay.

    Every lifecycle change uses the canonical State writer (CAS) and leases
    use fences.  Events/audits emitted here belong to the same transaction:
    if any action fails, all writes from this plan roll back together.
    """
    wid = str(plan.get("workflow_id") or "")
    snap = plan.get("_snapshot") or {}
    wf = snap.get("workflow") or {
        "id": wid, "task_id": plan.get("task_id"),
        "definition": {}, "steps": [],
    }
    task = snap.get("task")
    units_by_id = {u["slice_id"]: u for u in snap.get("units") or []}
    steps_by_id = snap.get("steps_by_id") or {}
    stamp_dt = parse_utc(now) if isinstance(now, str) else (
        now or snap.get("now") or datetime.now(timezone.utc))
    stamp = stamp_dt.isoformat() if isinstance(stamp_dt, datetime) else now_iso()
    started: list[str] = []
    waiting_human: list[str] = []
    failed: list[str] = []
    deferred: list[str] = []
    skipped: list[str] = []
    preflight_blocked: list[str] = []
    preflight_results: dict[str, dict] = {}
    data_changed = False

    savepoint = "dispatch_plan_commit"
    # Acquire the SQLite write lock before any read inside this commit. In
    # WAL mode a deferred transaction that reads first and upgrades later can
    # fail immediately with SQLITE_BUSY_SNAPSHOT when another task commits in
    # between; BEGIN IMMEDIATE serializes writers cleanly via busy_timeout.
    started_tx = not conn.in_transaction
    if started_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"SAVEPOINT {savepoint}")
    except BaseException:
        if started_tx:
            conn.rollback()
        raise
    token = _PLAN_COMMIT_DEPTH.set(_PLAN_COMMIT_DEPTH.get() + 1)
    try:
        if not snap:
            raise ConflictError("dispatch requires a plan snapshot")
        # A pending Slice alone cannot prove its dependencies or owner stayed
        # unchanged while waiting for the writer. Check the whole plan once.
        current = conn.execute(
            "SELECT w.status, w.task_id, t.status AS task_status, t.archived_at, "
            "s.version FROM workflows w JOIN tasks t ON t.id=w.task_id "
            "LEFT JOIN workflow_schedule s ON s.workflow_id=w.id WHERE w.id=?",
            (wid,)).fetchone()
        actions = list(plan.get("actions") or [])
        note = None
        if not current or current["status"] != "running":
            note = "workflow_not_running"
        elif (current["archived_at"] is not None
              or current["task_status"] in ("done", "closed", "in_review")):
            note = "task_inactive"
        elif current["version"] is None:
            # A lost marker must not make two unversioned graphs compare
            # equal. Repair only the marker, then replan on the next tick.
            conn.execute("INSERT INTO workflow_schedule(workflow_id, version) "
                         "VALUES (?,randomblob(16))", (wid,))
            note = "schedule_repaired"
        elif (wid != snap["workflow_id"] or current["task_id"] != wf["task_id"]
              or current["version"] != snap.get("schedule_version")):
            note = "stale_plan"
        elif not _capacity_available(conn, snap, actions):
            note = "stale_capacity"
        if note:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            if started_tx:
                if note == "schedule_repaired" and commit:
                    conn.commit()
                elif note != "schedule_repaired":
                    conn.rollback()
            return {
                "started": [], "waiting_human": [], "failed": [],
                "deferred": [], "skipped": [
                    str(action.get("slice_id") or "")
                    for action in actions],
                "changed": False, "note": note,
            }
        # Collect deferred events/audits separately so they execute even when
        # no Slice starts (e.g. provider circuit / freeze observations).
        from . import reviews, step_failure, durable_recovery, step_recovery

        for action in actions:
            kind = str(action.get("kind") or "")
            sid = str(action.get("slice_id") or "")
            unit = units_by_id.get(sid)
            step = dict((unit or {}).get("step_payload") or {})
            step.setdefault("workflow_id", wid)
            step.setdefault("step_id", sid)
            step.setdefault("slice_id", sid)

            if kind == ACTION_DISPATCH:
                role = str(action.get("role_slug")
                           or step.get("role_slug") or "")
                current = _current_slice_status(conn, wid, sid)
                if current != "pending":
                    skipped.append(sid)
                    continue
                from . import context_preflight
                pf = context_preflight.preflight_slice(
                    conn, workflow_id=wid, slice_id=sid,
                    task_id=str(wf.get("task_id") or "") or None,
                    role_slug=role)
                if context_preflight.should_intercept(pf):
                    # Re-checked inside the commit transaction so a plan built
                    # before a context gap appeared cannot start a doomed run.
                    preflight_blocked.append(sid)
                    deferred.append(sid)
                    preflight_results[sid] = pf
                    continue
                try:
                    lease = leases.acquire(
                        conn, "step", f"{wid}:{sid}", holder_type="role",
                        holder=role,
                        meta={"task_id": wf.get("task_id"),
                              "workflow_id": wid, "step_id": sid},
                        commit=False)
                except ConflictError:
                    skipped.append(sid)
                    continue
                claimed = workflow_state.transition_step(
                    conn, wid, sid, "running", from_statuses=("pending",),
                    fields={
                        "run_id": None, "started_at": stamp,
                        "ended_at": None, "summary": None,
                        "failure_reason": None, "next_retry_at": None,
                        "lease_id": lease["id"],
                        "fence_token": int(lease["fence"]),
                    }, now=stamp)
                if not claimed:
                    leases.release(conn, lease["id"], commit=False,
                                   owner=role, fence=lease.get("fence"))
                    skipped.append(sid)
                    continue
                data_changed = True
                try:
                    step_failure.resolve(
                        conn, workflow_id=wid, step_id=sid,
                        by="system", note="step_dispatched", now=stamp)
                except Exception:  # noqa: BLE001 - card close never blocks
                    pass
                from .workflow_execution import step_prompt
                prompt = step_prompt(wf, step, task)
                run_id = None
                try:
                    run = _invoke_starter(
                        starter, role, str(wf.get("task_id") or ""), prompt,
                        step)
                    run_id = (run or {}).get("id")
                except BaseException:
                    # Roll back the whole transaction/savepoint; no partial
                    # Slice/lease/run survives a failed starter.
                    raise
                if run_id:
                    workflow_state.bind_step_run(conn, wid, sid, run_id)
                    leases.bind_run(
                        conn, lease["id"], run_id, owner=role,
                        fence=int(lease["fence"]), commit=False)
                if str(step.get("failure_note") or "").strip():
                    workflow_state.update_step_fields(
                        conn, wid, sid, {"failure_note": None},
                        from_statuses=("running",))
                step.update({
                    "status": "running", "run_id": run_id,
                    "lease_id": lease["id"],
                    "fence_token": int(lease["fence"]),
                    "started_at": stamp,
                })
                _emit_running_activity(conn, wf, step, role, run_id)
                started.append(sid)
                continue

            if kind == ACTION_WAITING_HUMAN:
                current = _current_slice_status(conn, wid, sid)
                if current != "pending":
                    skipped.append(sid)
                    continue
                claimed = workflow_state.transition_step(
                    conn, wid, sid, "submitted", from_statuses=("pending",),
                    fields={"submitted_at": stamp},
                    expressions=(("summary=COALESCE(summary, ?)",
                                  ("等待人工决策",)),),
                    now=stamp)
                if not claimed:
                    skipped.append(sid)
                    continue
                data_changed = True
                try:
                    reviews.ensure_packet(
                        conn, wf, {**step, "summary": None,
                                   "status": "submitted"},
                        created_by="system", commit=False)
                except Exception:  # noqa: BLE001 - preserve old best effort? old didn't catch
                    raise
                _emit_action_activity(
                    conn, wf, step, "submitted", summary="等待人工决策")
                waiting_human.append(sid)
                continue

            if kind == ACTION_FAIL:
                current = _current_slice_status(conn, wid, sid)
                if current != "pending":
                    skipped.append(sid)
                    continue
                role = str(step.get("role_slug") or action.get("role_slug") or "")
                reason = str(action.get("reason") or "role_unavailable")
                failure_reason = ("role_unavailable" if reason == "role_unavailable"
                                  else reason)
                summary = (f"角色 {role} 已禁用，无法派发" if reason == "role_unavailable"
                           else f"无法派发：{reason}")
                transitioned = workflow_state.transition_step(
                    conn, wid, sid, "failed", from_statuses=("pending",),
                    fields={"failure_reason": failure_reason,
                            "summary": summary, "ended_at": stamp},
                    now=stamp)
                if not transitioned:
                    skipped.append(sid)
                    continue
                data_changed = True
                _emit_action_activity(
                    conn, wf, step, "failed",
                    summary=(f"角色 {role} 已禁用，无法派发；启用角色后人工重试该步骤。"
                             if reason == "role_unavailable"
                             else f"步骤无法派发：{reason}"))
                if reason == "role_unavailable":
                    ledger.emit_activity(
                        conn, task_id=wf.get("task_id"), role_slug="workflow",
                        kind="comment",
                        payload=jdumps({"body": (
                            f"步骤「{step.get('title') or sid}」的角色 "
                            f"{role} 已禁用，步骤已标记 failed；"
                            "请启用角色后在任务详情重试。")}),
                        now=stamp)
                    try:
                        durable_recovery.record_terminal_failure(
                            conn, wf, {**step, "status": "failed",
                                       "failure_reason": "role_unavailable"},
                            reason=f"角色 {role} 已禁用，无法派发",
                            failure_class="role_unavailable", now=stamp)
                    except Exception:  # noqa: BLE001 - escalation best effort
                        pass
                failed.append(sid)
                continue

            if kind == ACTION_DEFER:
                # Field updates are part of the same transaction (e.g. runtime
                # unavailable reason persisted while Slice stays pending).
                for field, value in (action.get("field_updates") or {}).items():
                    if _current_slice_status(conn, wid, sid) != "pending":
                        break
                    if not field.isidentifier():
                        continue
                    try:
                        current_row = conn.execute(
                            f"SELECT {field} FROM workflow_slices "
                            "WHERE workflow_id=? AND slice_id=?",
                            (wid, sid)).fetchone()
                    except sqlite3.OperationalError:
                        current_row = None
                    if current_row is not None and current_row[field] == value:
                        continue
                    if workflow_state.update_step_fields(
                            conn, wid, sid, {field: value},
                            from_statuses=("pending",), now=stamp):
                        data_changed = True
                if action.get("event") is not None:
                    deferred.append(sid)
                continue

        # Deferred dispatch.deferred events (deduped against preloaded and
        # freshly written rows) and dispatch policy audits.
        if plan.get("deferred"):
            from . import workflow_execution as wf_exec
            latest = _load_deferred_events(conn, str(wf.get("task_id") or "")) \
                if wf.get("task_id") else {}
            for event in plan["deferred"]:
                sid = str(event.get("slice_id") or "")
                payload = {k: v for k, v in event.items() if k != "slice_id"}
                canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
                previous = json.dumps(latest.get(sid) or {},
                                      ensure_ascii=False, sort_keys=True)
                if previous == canonical:
                    continue
                step = dict((units_by_id.get(sid) or {}).get("step_payload") or {})
                ledger.emit(
                    conn, "dispatch.deferred",
                    task_id=wf.get("task_id"), workflow_id=wid,
                    execution_no=wf.get("execution_no"),
                    step_id=sid,
                    slice_key=step.get("cycle_key"),
                    slice_id=sid,
                    cycle_id=step.get("cycle_id"),
                    loop_item_id=step.get("loop_item_id") or step.get("loop_id"),
                    actor_type="system", actor="scheduler",
                    payload=payload, coords_resolved=True)
                latest[sid] = payload
                data_changed = True
        if plan.get("audits"):
            from . import dispatch_policy as policy_service
            task_id = str(wf.get("task_id") or "") or None
            known = _load_dispatch_audits(conn, task_id) if task_id else {}
            for audit in plan["audits"]:
                action_name = str(audit.get("action") or "")
                role = str(audit.get("role_slug") or "")
                payload = audit.get("payload") or {}
                canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
                if known.get((action_name, role)) == canonical:
                    continue
                ledger.emit_audit(
                    conn, role_slug=role or None, task_id=task_id,
                    action=action_name, payload=payload,
                    now=audit.get("now") or stamp)
                known[(action_name, role)] = canonical
                data_changed = True

        try:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        except sqlite3.OperationalError as exc:
            # A legacy starter may have called conn.commit() directly (closing
            # the savepoint).  The work is already durable; continue.
            if "no such savepoint" not in str(exc).lower():
                raise
        if commit:
            conn.commit()
    except BaseException:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        except sqlite3.Error:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        if started_tx:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        raise
    finally:
        _PLAN_COMMIT_DEPTH.reset(token)
    return {
        "started": started,
        "waiting_human": waiting_human,
        "failed": failed,
        "deferred": deferred,
        "skipped": skipped,
        "preflight_blocked": preflight_blocked,
        "preflight_results": preflight_results,
        "changed": data_changed,
    }


# ---------------------------------------------------------------------------
# Shadow comparison
# ---------------------------------------------------------------------------


def _decision_map(decisions: Any) -> dict[str, dict]:
    if isinstance(decisions, Mapping):
        out: dict[str, dict] = {}
        for key, value in decisions.items():
            if isinstance(value, Mapping):
                sid = str(value.get("slice_id") or key)
                out[sid] = {
                    "slice_id": sid,
                    "action": str(value.get("action") or ""),
                    "reason": str(value.get("reason")
                                  or value.get("decision_reason") or ""),
                }
        return out
    out = {}
    for item in decisions or []:
        if isinstance(item, Mapping):
            sid = str(item.get("slice_id") or item.get("step_id") or "")
            if sid:
                out[sid] = {
                    "slice_id": sid,
                    "action": str(item.get("action") or ""),
                    "reason": str(item.get("reason")
                                  or item.get("decision_reason") or ""),
                }
    return out


def compare_decisions(legacy: Any, plan: Mapping | Any) -> dict:
    """Compare normalized old/new decisions and return structured diffs."""
    legacy_map = _decision_map(legacy)
    plan_map = _decision_map(plan.get("decisions", {})
                             if isinstance(plan, Mapping) else plan)
    differences: list[dict] = []
    legacy_started = [sid for sid, item in legacy_map.items()
                      if item["action"] == ACTION_DISPATCH]
    plan_started = [
        str(item["slice_id"])
        for item in (plan.get("dispatches", [])
                     if isinstance(plan, Mapping) else [])
    ]
    if legacy_started != plan_started:
        differences.append({
            "kind": "dispatch_order",
            "legacy": legacy_started,
            "plan": plan_started,
        })
    all_ids = sorted(set(legacy_map) | set(plan_map))
    for sid in all_ids:
        old = legacy_map.get(sid)
        new = plan_map.get(sid)
        if old is None or new is None:
            differences.append({
                "kind": "missing_decision",
                "slice_id": sid,
                "legacy": old,
                "plan": new,
            })
            continue
        if old["action"] != new["action"] or old["reason"] != new["reason"]:
            differences.append({
                "kind": "decision_mismatch",
                "slice_id": sid,
                "legacy": old,
                "plan": new,
            })
    return {
        "same": not differences,
        "differences": differences,
        "compared": len(all_ids),
        "legacy_dispatches": legacy_started,
        "plan_dispatches": plan_started,
        "legacy_decisions": legacy_map,
        "plan_decisions": plan_map,
    }


def record_shadow(conn: sqlite3.Connection, workflow_id: str,
                  comparison: Mapping, *, now: str | None = None,
                  task_id: str | None = None) -> dict:
    """Persist shadow comparison outcome to audit (diff rows are explicit)."""
    payload = {
        "workflow_id": workflow_id,
        "task_id": task_id,
        "same": bool(comparison.get("same")),
        "compared": int(comparison.get("compared") or 0),
        "diff_count": len(comparison.get("differences") or []),
        "differences": list(comparison.get("differences") or []),
        "legacy_dispatches": list(comparison.get("legacy_dispatches") or []),
        "plan_dispatches": list(comparison.get("plan_dispatches") or []),
    }
    stamp = now or now_iso()
    ledger.emit_audit(
        conn, role_slug="scheduler", task_id=task_id,
        action=AUDIT_SHADOW, payload=payload, now=stamp)
    if not comparison.get("same"):
        ledger.emit_audit(
            conn, role_slug="scheduler", task_id=task_id,
            action=AUDIT_SHADOW_DIFF, payload=payload, now=stamp)
    return payload


def shadow_report(conn: sqlite3.Connection, *,
                  workflow_id: str | None = None) -> dict:
    """Read the latest shadow comparison and total diff counts from audit."""
    rows = _table_rows(
        conn,
        "SELECT id, action, payload_json, created_at FROM audit "
        "WHERE action IN (?, ?) ORDER BY id DESC",
        (AUDIT_SHADOW, AUDIT_SHADOW_DIFF))
    matched = []
    for row in rows:
        payload = _as_dict(row.get("payload_json"))
        if workflow_id and str(payload.get("workflow_id") or "") != workflow_id:
            continue
        matched.append({"id": row["id"], "action": row["action"],
                        "created_at": row["created_at"], "payload": payload})
    diffs = [item for item in matched if item["action"] == AUDIT_SHADOW_DIFF]
    latest = matched[0] if matched else None
    return {
        "comparisons": len([item for item in matched
                            if item["action"] == AUDIT_SHADOW]),
        "diff_comparisons": len(diffs),
        "total_differences": sum(int((item["payload"] or {}).get("diff_count") or 0)
                                 for item in diffs),
        "latest": latest,
    }


__all__ = [
    "ACTION_DEFER", "ACTION_DISPATCH", "ACTION_FAIL", "ACTION_SKIP",
    "ACTION_WAITING_HUMAN", "AUDIT_SHADOW", "AUDIT_SHADOW_DIFF", "MODE_LEGACY",
    "MODE_PLAN", "MODE_SHADOW", "MODES", "build_plan", "commit_plan",
    "compare_decisions", "dispatch_mode", "explain", "in_plan_commit",
    "load_snapshot", "record_shadow", "shadow_report",
]
