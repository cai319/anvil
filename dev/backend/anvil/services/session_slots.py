"""v1.8x #224: per-Slice session slots, resume predicate, TTL and recovery.

This is the canonical read/decision layer over the additive ``context_slots``
table (#210). ``role_task_sessions`` stays the runtime's authoritative store;
this service never writes it, but every slot decision is expressed against the
same explicit address so the two views agree.

Address (spec §4.9 / Appendix D):

====================  =========================================  ================
scope                 unique key                                 stage
====================  =========================================  ================
slice                 ``(workflow_id, slice_id, stage)``          ``work`` only
task                  ``(role_slug, task_id, stage)``             planning/clarify
global                ``(role_slug, NULL, NULL)``                 —
aux                   ``(role_slug, NULL, stage)``                aux:<run_id>
reply                 ``(reply_run_id)``                          reply
====================  =========================================  ================

Recovery (spec §4.9): ``role_slug``/``runtime_id``/``cwd``/``model_id`` are the
resume predicate; any mismatch (or a permission shrink, or an expired binding)
forces a fresh session. TTL is measured from the last legal use: 14 days for
Slice bindings and 30 days for Task/global bindings. The reaper reclaims only
non-active, expired bindings; the row (and a ``context_slot.reaped`` event) is
retained for audit.
"""
from __future__ import annotations

import json
import sqlite3

from ..db import v18x_context
from ..util import now_iso, parse_utc
from . import ledger

SESSION_MODES = ("fresh", "resume", "fresh_with_handoff")
_ACTIVE_STATUSES = ("starting", "busy")


def _as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return [str(item) for item in parsed] if isinstance(parsed, list) else []
    return [str(item) for item in value]


def _slot_dict(row: sqlite3.Row | dict | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    data["permissions"] = _as_list(data.pop("permissions_json", None))
    return data


def coordinates(*, role_slug: str, task_id: str | None = None,
                workflow_id: str | None = None, slice_id: str | None = None,
                stage: str | None = None,
                reply_run_id: str | None = None) -> dict:
    """Return the explicit coordinates and derived scope/stage for a slot."""
    if not str(role_slug or "").strip():
        raise ValueError("role_slug is required for a context slot")
    scope = v18x_context.slot_scope(
        reply_run_id=reply_run_id, slice_id=slice_id, task_id=task_id,
        stage=stage)
    stage_text = str(stage or "").strip() or None
    if scope == "slice":
        # Business Slices only ever use stage=work; verify/fix/decide are
        # independent Slices or Task gates, not an extra stage of the same one.
        stage_text = "work"
    elif scope == "reply":
        stage_text = "reply"
    elif scope == "task" and not stage_text:
        stage_text = "planning"
    return {
        "role_slug": role_slug,
        "task_id": task_id,
        "workflow_id": workflow_id,
        "slice_id": slice_id,
        "stage": stage_text,
        "reply_run_id": reply_run_id,
        "scope": scope,
    }


def _slot_id(coords: dict) -> str:
    return v18x_context._slot_id(
        coords["role_slug"], coords["task_id"], coords["slice_id"],
        coords["stage"], coords["reply_run_id"], coords["workflow_id"])


def _load(conn: sqlite3.Connection, coords: dict) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM context_slots WHERE slot_id=?",
        (_slot_id(coords),)).fetchone()


def _before_or_equal(left: str | None, right: str | None) -> bool:
    a, b = parse_utc(left), parse_utc(right)
    return bool(a is not None and b is not None and a <= b)


def resume_blockers(slot: dict | None, *, role_slug: str,
                    runtime_id: str | None = None, cwd: str | None = None,
                    model_id: str | None = None, permissions=None,
                    now: str | None = None) -> list[str]:
    """List the reasons a stored binding cannot be resumed (empty = resumable)."""
    if slot is None:
        return ["no_slot"]
    blockers: list[str] = []
    if slot.get("status") == "reaped":
        blockers.append("reaped")
    if not str(slot.get("session_id") or "").strip():
        blockers.append("session_missing")
    if str(slot.get("role_slug") or "") != str(role_slug):
        blockers.append("role_mismatch")
    if runtime_id and slot.get("runtime_id") and slot["runtime_id"] != runtime_id:
        blockers.append("runtime_mismatch")
    if cwd and slot.get("cwd") and slot["cwd"] != cwd:
        blockers.append("cwd_mismatch")
    if model_id and slot.get("model_id") and slot["model_id"] != model_id:
        blockers.append("model_mismatch")
    stored = set(slot.get("permissions") or _as_list(
        slot.get("permissions_json")))
    current = set(permissions) if permissions is not None else None
    # A permission that the binding had but the caller no longer holds is a
    # shrink: the recovered session could still act with the old authority.
    # Expansion (new permissions only) does not force a fresh session.
    if stored and current is not None and (stored - current):
        blockers.append("permission_shrink")
    expires_at = slot.get("expires_at") or v18x_context.slot_expiry(
        slot.get("scope") or "global",
        slot.get("last_used_at") or slot.get("updated_at"))
    if _before_or_equal(expires_at, now or now_iso()):
        blockers.append("expired")
    return blockers


def decide(conn: sqlite3.Connection, *, role_slug: str,
           task_id: str | None = None, workflow_id: str | None = None,
           slice_id: str | None = None, stage: str | None = None,
           reply_run_id: str | None = None, runtime_id: str | None = None,
           cwd: str | None = None, model_id: str | None = None,
           permissions=None, requested: str | None = None,
           handoff_available: bool = False,
           now: str | None = None) -> dict:
    """Choose ``fresh`` / ``resume`` / ``fresh_with_handoff`` for an address.

    Read-only: it never mutates the slot. ``bind``/``touch`` record a legal use.
    """
    coords = coordinates(
        role_slug=role_slug, task_id=task_id, workflow_id=workflow_id,
        slice_id=slice_id, stage=stage, reply_run_id=reply_run_id)
    row = _load(conn, coords)
    slot = _slot_dict(row)
    if requested is not None and requested not in SESSION_MODES:
        raise ValueError(f"unknown session mode {requested!r}")
    requested_mode = requested or (
        "resume" if slot and str(slot.get("session_id") or "").strip()
        else "fresh")

    blockers = resume_blockers(
        slot, role_slug=role_slug, runtime_id=runtime_id, cwd=cwd,
        model_id=model_id, permissions=permissions, now=now)

    if requested_mode == "fresh":
        actual, reason = "fresh", "requested_fresh"
    elif requested_mode == "fresh_with_handoff":
        actual, reason = "fresh_with_handoff", "requested_handoff"
    elif not blockers:
        actual, reason = "resume", "predicate_ok"
    else:
        actual = "fresh_with_handoff" if handoff_available else "fresh"
        reason = ",".join(blockers)

    resumable = actual == "resume"
    return {
        "scope": coords["scope"],
        "slot_id": slot["slot_id"] if slot else None,
        "requested_mode": requested_mode,
        "actual_mode": actual,
        "mode": actual,
        "reason": reason,
        "blockers": blockers,
        "recovery_point_verified": resumable,
        "recovery_location": slot.get("session_id") if resumable else None,
        "slot": slot,
    }


def bind(conn: sqlite3.Connection, *, role_slug: str,
         task_id: str | None = None, workflow_id: str | None = None,
         slice_id: str | None = None, stage: str | None = None,
         reply_run_id: str | None = None, session_id: str = "",
         runtime_id: str | None = None, cwd: str | None = None,
         workspace_path: str | None = None, model_id: str | None = None,
         permissions=None, status: str = "idle",
         context_tokens: int | None = None,
         last_seen_activity_id: int = 0,
         last_error: str | None = None,
         now: str | None = None) -> str:
    """Bind a native session to an address and record one legal use.

    Refreshes ``last_used_at`` and pushes ``expires_at`` out by the scope TTL.
    """
    coords = coordinates(
        role_slug=role_slug, task_id=task_id, workflow_id=workflow_id,
        slice_id=slice_id, stage=stage, reply_run_id=reply_run_id)
    stamp = now or now_iso()
    expires_at = v18x_context.slot_expiry(coords["scope"], stamp)
    return v18x_context.shadow_context_slot(
        conn,
        role_slug=coords["role_slug"],
        task_id=coords["task_id"],
        workflow_id=coords["workflow_id"],
        slice_id=coords["slice_id"],
        stage=coords["stage"],
        reply_run_id=coords["reply_run_id"],
        session_id=session_id,
        runtime_id=runtime_id,
        cwd=cwd,
        workspace_path=workspace_path,
        model_id=model_id,
        permissions_json=v18x_context.permissions_json(permissions),
        status=status,
        context_tokens=context_tokens,
        last_seen_activity_id=last_seen_activity_id,
        last_active_at=stamp,
        last_used_at=stamp,
        expires_at=expires_at,
        last_error=last_error,
        created_at=stamp,
        updated_at=stamp,
    )


def touch(conn: sqlite3.Connection, slot_id: str, *,
          now: str | None = None, commit: bool = True) -> bool:
    """Record a legal use of ``slot_id``; reaped slots are left alone."""
    row = conn.execute(
        "SELECT scope FROM context_slots WHERE slot_id=?", (slot_id,)).fetchone()
    if row is None or row["scope"] is None:
        return False
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE context_slots SET last_used_at=?, expires_at=?, updated_at=? "
        "WHERE slot_id=? AND status<>'reaped'",
        (stamp, v18x_context.slot_expiry(row["scope"], stamp), stamp, slot_id))
    if commit:
        conn.commit()
    return bool(cur.rowcount)


def get(conn: sqlite3.Connection, slot_id: str) -> dict | None:
    return _slot_dict(conn.execute(
        "SELECT * FROM context_slots WHERE slot_id=?", (slot_id,)).fetchone())


def list_slots(conn: sqlite3.Connection, *, role_slug: str | None = None,
               scope: str | None = None) -> list[dict]:
    clauses, params = [], []
    if role_slug is not None:
        clauses.append("role_slug=?")
        params.append(role_slug)
    if scope is not None:
        clauses.append("scope=?")
        params.append(scope)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        "SELECT * FROM context_slots" + where +
        " ORDER BY COALESCE(last_used_at, updated_at) DESC", tuple(params)
    ).fetchall()
    return [_slot_dict(row) for row in rows]


def _active_lease(conn: sqlite3.Connection, slot: dict,
                  now: str) -> bool:
    wf, sid, task_id = slot.get("workflow_id"), slot.get("slice_id"), slot.get("task_id")
    if sid:
        keys = [f"{wf}:{sid}"] if wf else []
        sql = ("SELECT 1 FROM leases WHERE status='active' "
               "AND expires_at IS NOT NULL AND expires_at > ? "
               "AND resource_type IN ('slice','step') ")
        params: list[object] = [now]
        if keys:
            sql += "AND resource_key=? "
            params.append(keys[0])
        else:
            sql += "AND resource_key LIKE ? "
            params.append(f"%:{sid}")
        if conn.execute(sql + "LIMIT 1", tuple(params)).fetchone():
            return True
    if task_id and not sid:
        row = conn.execute(
            "SELECT 1 FROM leases WHERE status='active' "
            "AND expires_at IS NOT NULL AND expires_at > ? "
            "AND resource_type='task' AND resource_key=? LIMIT 1",
            (now, task_id)).fetchone()
        if row is not None:
            return True
    return False


def _slot_expiry(slot: dict) -> str:
    return slot.get("expires_at") or v18x_context.slot_expiry(
        slot.get("scope") or "global",
        slot.get("last_used_at") or slot.get("updated_at"))


def reap(conn: sqlite3.Connection, *, now: str | None = None,
         commit: bool = True) -> list[dict]:
    """Reclaim expired, non-active bindings; keep the rows and emit audit.

    Returns one entry per reclaimed slot. Active slots (busy/starting or held
    by an active lease) are never reclaimed, even when their TTL has passed.
    """
    stamp = now or now_iso()
    rows = conn.execute(
        "SELECT * FROM context_slots WHERE status NOT IN ('busy','starting','reaped')"
    ).fetchall()
    reaped: list[dict] = []
    for row in rows:
        slot = _slot_dict(row)
        if not _before_or_equal(_slot_expiry(slot), stamp):
            continue
        if _active_lease(conn, slot, stamp):
            continue
        conn.execute(
            "UPDATE context_slots SET status='reaped', session_id='', "
            "last_error='ttl_reaped', updated_at=? WHERE slot_id=?",
            (stamp, slot["slot_id"]))
        event_id = ledger.emit(
            conn, "context_slot.reaped", task_id=slot.get("task_id"),
            workflow_id=slot.get("workflow_id"),
            slice_key=slot.get("slice_id"),
            actor_type="system",
            payload={"slot_id": slot["slot_id"], "role_slug": slot["role_slug"],
                     "scope": slot["scope"], "reason": "ttl_expired",
                     "expires_at": _slot_expiry(slot)})
        reaped.append({
            "slot_id": slot["slot_id"],
            "role_slug": slot["role_slug"],
            "scope": slot["scope"],
            "reason": "ttl_expired",
            "event_id": event_id,
        })
    if commit:
        conn.commit()
    return reaped
