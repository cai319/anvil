"""Correlate a watchdog nudge with a single model turn.

Reserve the existing nudge unit before pump, so fast results can settle it and
lost receipts cannot cause unbounded free retries. Only a confirmed empty turn
or a rejected pump may release it. Neither rewinds the idle cooldown. No token
counts, prompt text or tool arguments are stored in the reservation.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from uuid import uuid4

from ..util import parse_utc

from . import canonical_steps, ledger, run_delivery, runs, workflow_state

MAX_EMPTY = 3
DELIVERY_EXHAUSTED = "wake_delivery_exhausted"
_MARKER = re.compile(r"\[wake:([a-f0-9]{32})\]")


def receipt_id(note: str | None) -> str | None:
    """Only use the note materialized for this delivery, never a later one."""
    ids = _MARKER.findall(note or "")
    return ids[-1] if ids else None


def classify(event: dict, *, acted: bool) -> str:
    """Treat missing/partial counters and errors conservatively."""
    if event.get("type") != "result" or event.get("parent_tool_use_id"):
        return "unknown"
    if acted or str(event.get("result") or "").strip():
        return "executed"
    if event.get("is_error") or event.get("error"):
        return "unknown"
    usage = event.get("usage")
    if not isinstance(usage, dict):
        return "unknown"
    counters = [usage.get("input_tokens"), usage.get("output_tokens")]
    counters.extend(usage.get(k, 0) for k in (
        "cache_creation_input_tokens", "cache_read_input_tokens"))
    if any(type(v) is not int or v < 0 for v in counters):
        return "unknown"
    if any(counters):
        return "executed"
    # Never infer no work from a contradictory per-model report.
    for field in ("model_usage_since_last_result", "modelUsage"):
        models = event.get(field)
        if not models:
            continue
        if not isinstance(models, dict):
            return "unknown"
        for model in models.values():
            if not isinstance(model, dict):
                return "unknown"
            if any(type(model.get(k)) is not int or model[k] != 0
                   for k in ("inputTokens", "outputTokens")):
                return "unknown"
            if model.get("cacheCreationInputTokens") or model.get("cacheReadInputTokens"):
                return "unknown"
    return "empty"


def in_flight(conn: sqlite3.Connection, run_id: str, now: datetime) -> bool:
    """Do not fail a run just because an in-flight reservation reached the cap.

    The durable delivery queue owns its own retries and lease expiry. Bridge
    the short interval before pump makes that row visible, but a scheduler
    crash between commit and pump must not leave a permanent wait.
    """
    if run_delivery.active_for_run(conn, run_id):
        return True
    row = conn.execute(
        "SELECT issued_at FROM step_wake_requests WHERE run_id=? AND outcome='pumping'",
        (run_id,)).fetchone()
    issued = parse_utc(row["issued_at"]) if row else None
    return issued is not None and 0 <= (now - issued).total_seconds() < 60


def pumped(conn: sqlite3.Connection, run_id: str, wake_id: str) -> None:
    """A synchronous receipt may already have settled this exact request."""
    conn.execute(
        "UPDATE step_wake_requests SET outcome='pending' "
        "WHERE run_id=? AND wake_id=? AND outcome='pumping'", (run_id, wake_id))


def exhausted(conn: sqlite3.Connection, row) -> bool:
    return conn.execute(
        "SELECT 1 FROM step_wake_requests WHERE run_id=? AND workflow_id=? "
        "AND step_id=? AND issued_at=? AND failures>=?",
        (row["run_id"], row["workflow_id"], row["step_id"],
         row["last_nudge_at"], MAX_EMPTY)).fetchone() is not None


def reserve(conn: sqlite3.Connection, row, note: str, now: datetime) -> str | None:
    """Serialize the snapshot check, debit and single-use continuation."""
    wid, sid, rid = row["workflow_id"], row["step_id"], row["run_id"]
    with runs.session_transaction(conn):
        step = canonical_steps.get_step_row(conn, wid, sid)
        if (not step or step["status"] != "running" or
                any(step[key] != row[key] for key in (
                    "run_id", "started_at", "last_nudge_at", "nudge_count", "recovery_count"))):
            return None
        if not conn.execute(
                "SELECT 1 FROM runs r JOIN workflows w ON w.id=? AND w.task_id=r.task_id "
                "JOIN tasks t ON t.id=w.task_id WHERE r.id=? AND r.status='suspended' "
                "AND r.suspend_kind IS ? AND r.role_slug=? AND w.status='running' "
                "AND t.archived_at IS NULL AND t.status NOT IN ('done','closed')",
                (wid, rid, row["run_suspend_kind"], row["role_slug"])).fetchone():
            return None
        if in_flight(conn, rid, now) or exhausted(conn, row):
            return None
        wake_id = uuid4().hex
        if not workflow_state.record_step_nudge(conn, wid, sid, now=now.isoformat()):
            return None
        conn.execute(
            "INSERT INTO step_wake_requests(run_id,workflow_id,step_id,wake_id,issued_at,"
            "nudge_no,outcome,failures) VALUES (?,?,?,?,?,?,'pumping',0) "
            "ON CONFLICT(run_id) DO UPDATE SET workflow_id=excluded.workflow_id, "
            "step_id=excluded.step_id, wake_id=excluded.wake_id, issued_at=excluded.issued_at, "
            "nudge_no=excluded.nudge_no, outcome='pumping', "
            "failures=CASE WHEN issued_at=? THEN failures ELSE 0 END",
            (rid, wid, sid, wake_id, now.isoformat(), int(row["nudge_count"] or 0) + 1,
             row["last_nudge_at"]))
        runs.append_wake_note(conn, rid, f"{note} [wake:{wake_id}]")
        return wake_id


def settle(conn: sqlite3.Connection, run_id: str, wake_id: str, outcome: str) -> bool:
    """Compare-and-set once. Old turns cannot credit a replacement attempt."""
    if outcome not in ("empty", "pump_failed", "executed", "unknown"):
        raise ValueError("unknown nudge outcome")
    with runs.session_transaction(conn):
        req = conn.execute(
            "SELECT q.*, r.task_id, r.role_slug, r.status FROM step_wake_requests q "
            "JOIN runs r ON r.id=q.run_id WHERE q.run_id=? AND q.wake_id=? "
            "AND q.outcome IN ('pumping','pending')", (run_id, wake_id)).fetchone()
        if req is None:
            return False
        wid, sid = req["workflow_id"], req["step_id"]
        if outcome == "pump_failed" and (
                req["status"] != "suspended" or run_delivery.active_for_run(conn, run_id)):
            # A throwing pump may already have delivered. Leave the reservation
            # in place so a matching result can still close it.
            pumped(conn, run_id, wake_id)
            return False
        refund = outcome in ("empty", "pump_failed")
        if refund:
            step = canonical_steps.get_step_row(conn, wid, sid)
            if (not step or step["run_id"] != run_id or step["status"] != "running"
                    or step["last_nudge_at"] != req["issued_at"]
                    or step["nudge_count"] != req["nudge_no"]
                    or req["status"] not in ("running", "suspended")):
                return False
            if not workflow_state.update_step_fields(
                    conn, wid, sid, {"nudge_count": req["nudge_no"] - 1},
                    from_statuses=("running",)):
                return False
        conn.execute(
            "UPDATE step_wake_requests SET outcome=?, failures=? WHERE run_id=?",
            (outcome, req["failures"] + 1 if refund else 0, run_id))
        ledger.emit_audit(
            conn, role_slug=req["role_slug"], task_id=req["task_id"],
            action="step_nudge_settled", payload={
                "workflow_id": wid, "step_id": sid, "run_id": run_id,
                "wake_id": wake_id, "outcome": outcome, "refunded": refund})
        return True
