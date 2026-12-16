"""Persistent run delivery queue (#444).

A deep module over the run delivery wait state: enqueue a run once, coalesce
repeated wakes/mentions for the same run, record delivery attempts and the
next deliverable time, and release rows on delivery/drop.  Prompt rendering,
workspace projection and pinned snapshot materialization happen only when the
role actually delivers (see ``graph.nodes.resolve_delivery_plan`` and
``daemon`` queue delivery), never while the run waits in the queue.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import timedelta

from .. import config
from ..util import now_iso, now_utc, parse_utc

QUEUED = "queued"
DELIVERING = "delivering"
DELIVERED = "delivered"
DROPPED = "dropped"
ACTIVE_STATUSES = (QUEUED, DELIVERING)
TERMINAL_STATUSES = (DELIVERED, DROPPED)


def retry_delay_seconds(attempt: int) -> float:
    """Exponential backoff for one failed delivery attempt (1-based)."""
    base = max(0.0, float(getattr(
        config, "DELIVERY_RETRY_BACKOFF_SECONDS", 30.0)))
    cap = max(base, float(getattr(
        config, "DELIVERY_RETRY_MAX_BACKOFF_SECONDS", 600.0)))
    return min(cap, base * (2 ** max(0, int(attempt) - 1)))


def next_retry_at(attempt: int, *, now: str | None = None) -> str:
    """ISO timestamp for the next deliverable time after a failed attempt."""
    stamp = parse_utc(now) if now is not None else now_utc()
    if stamp is None:
        stamp = now_utc()
    return (stamp + timedelta(seconds=retry_delay_seconds(attempt))).isoformat()


def queue_scope_matches(row: object, *, task_id: str | None = None,
                        slice_key: str | None = None,
                        slice_id: str | None = None,
                        stage: str | None = None,
                        all_slices: bool = False,
                        key: str | None = None) -> bool:
    """Shared queue-item/DB-row scope predicate for reset/drop helpers.

    ``row`` may be a lightweight ``_Queued`` item or a ``run_deliveries``
    mapping. Stage matches use the explicit coordinates; otherwise the
    canonical context key is compared.
    """
    def field(name: str):
        if isinstance(row, dict):
            return row.get(name)
        try:
            return row[name]
        except (TypeError, IndexError, KeyError):
            return getattr(row, name, None)

    item_task = field("task_id")
    if task_id is not None and item_task != task_id:
        return False
    if all_slices:
        return item_task == task_id
    if stage is not None:
        return (item_task == task_id and field("stage") == stage
                and (slice_id is None or field("slice_id") == slice_id))
    if key is None:
        from .daemon_common import context_key
        key = context_key(task_id, slice_key, slice_id=slice_id, stage=stage)
    from .daemon_common import context_key
    return context_key(
        item_task, field("slice_key"), slice_id=field("slice_id"),
        stage=field("stage")) == key


def _row(row) -> dict | None:
    return dict(row) if row is not None else None


def get(conn: sqlite3.Connection, run_id: str) -> dict | None:
    """Latest delivery row for a run (active or historical)."""
    return _row(conn.execute(
        "SELECT * FROM run_deliveries WHERE run_id=? ORDER BY id DESC LIMIT 1",
        (run_id,)).fetchone())


def active_for_run(conn: sqlite3.Connection, run_id: str) -> dict | None:
    return _row(conn.execute(
        "SELECT * FROM run_deliveries WHERE run_id=? "
        "AND status IN ('queued','delivering') ORDER BY id DESC LIMIT 1",
        (run_id,)).fetchone())


def is_queued(conn: sqlite3.Connection, run_id: str) -> bool:
    """True when the run already has an active (queued or delivering) row."""
    return active_for_run(conn, run_id) is not None


def active_run_ids(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT run_id FROM run_deliveries "
        "WHERE status IN ('queued','delivering')").fetchall()
    return {str(r["run_id"]) for r in rows}


def _row_priority(value, fallback=100) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def enqueue(conn: sqlite3.Connection, run_id: str, *, priority: int | None = None,
            now: str | None = None, commit: bool = True) -> dict | None:
    """Persist (or coalesce) one queued delivery for ``run_id``.

    Repeated wake/mention/context-return pumps for the same run merge into the
    single active row: the minimum priority wins and the original enqueue time
    is preserved so waiting-age aging is never reset.
    """
    stamp = now or now_iso()
    run = conn.execute(
        "SELECT id, role_slug, task_id, step_id, cycle_key, slice_key, stage "
        "FROM runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        return None
    existing = active_for_run(conn, run_id)
    if existing is not None:
        merged_priority = min(
            _row_priority(existing.get("priority")),
            _row_priority(priority, existing.get("priority", 100)))
        conn.execute(
            "UPDATE run_deliveries SET "
            "role_slug=COALESCE(?, role_slug), task_id=COALESCE(?, task_id), "
            "slice_key=COALESCE(?, slice_key), slice_id=COALESCE(?, slice_id), "
            "stage=COALESCE(?, stage), priority=?, updated_at=? WHERE id=?",
            (run["role_slug"], run["task_id"],
             _run_cycle(run), _slice_id(run), run["stage"],
             merged_priority, stamp, existing["id"]))
        if commit:
            conn.commit()
        return get(conn, run_id)
    row = dict(run)
    conn.execute(
        "INSERT INTO run_deliveries "
        "(run_id, role_slug, task_id, slice_key, slice_id, stage, priority, "
        " status, enqueued_at, attempts, next_delivery_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,0,?,?)",
        (run_id, row["role_slug"], row["task_id"], _run_cycle(row),
         _slice_id(row), row.get("stage"),
         _row_priority(priority), QUEUED, stamp, stamp, stamp))
    if commit:
        conn.commit()
    return get(conn, run_id)


def _run_cycle(run) -> str | None:
    return run["cycle_key"] if run["cycle_key"] is not None else run["slice_key"]


def _slice_id(run) -> str | None:
    return str(run["step_id"] or "").strip() or None


def queued_for_role(conn: sqlite3.Connection, role_slug: str) -> list[dict]:
    """Active queued rows for one role in priority/FIFO order."""
    rows = conn.execute(
        "SELECT * FROM run_deliveries WHERE role_slug=? AND status='queued' "
        "ORDER BY priority ASC, enqueued_at ASC, id ASC",
        (role_slug,)).fetchall()
    return [dict(r) for r in rows]


def queued_for_task(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM run_deliveries WHERE task_id=? AND status IN "
        "('queued','delivering') ORDER BY priority ASC, enqueued_at ASC, id ASC",
        (task_id,)).fetchall()
    return [dict(r) for r in rows]


def all_queued(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM run_deliveries WHERE status='queued' "
        "ORDER BY priority ASC, enqueued_at ASC, id ASC").fetchall()
    return [dict(r) for r in rows]


def claim_delivering(conn: sqlite3.Connection, run_id: str, *,
                     now: str | None = None,
                     commit: bool = True) -> int | None:
    """Claim the active queued row as a delivery attempt; return its attempt no."""
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='delivering', attempts=attempts+1, "
        "claimed_at=?, updated_at=? WHERE run_id=? AND status='queued'",
        (stamp, stamp, run_id))
    if commit:
        conn.commit()
    if cur.rowcount <= 0:
        return None
    row = conn.execute(
        "SELECT attempts FROM run_deliveries WHERE run_id=? "
        "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    return int(row[0] or 0) if row is not None else 0


def mark_delivering(conn: sqlite3.Connection, run_id: str, *,
                    now: str | None = None,
                    commit: bool = True) -> bool:
    """Claim the active queued row as an actual delivery attempt."""
    return claim_delivering(
        conn, run_id, now=now, commit=commit) is not None


def mark_delivered(conn: sqlite3.Connection, run_id: str, *,
                   now: str | None = None,
                   commit: bool = True) -> bool:
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='delivered', delivered_at=?, "
        "next_delivery_at=NULL, claimed_at=NULL, updated_at=? "
        "WHERE run_id=? AND status IN ('queued','delivering')",
        (stamp, stamp, run_id))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def mark_dropped(conn: sqlite3.Connection, run_id: str, reason: str, *,
                 now: str | None = None,
                 commit: bool = True) -> bool:
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='dropped', dropped_reason=?, "
        "next_delivery_at=NULL, claimed_at=NULL, updated_at=? "
        "WHERE run_id=? AND status IN ('queued','delivering')",
        (str(reason or "dropped")[:200], stamp, run_id))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def release(conn: sqlite3.Connection, run_id: str, *, retry_at: str | None,
            reason: str | None = None, now: str | None = None,
            commit: bool = True) -> bool:
    """Return an in-flight row to queued with its next deliverable time."""
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='queued', claimed_at=NULL, "
        "next_delivery_at=?, dropped_reason=COALESCE(?, dropped_reason), "
        "updated_at=? WHERE run_id=? AND status IN ('queued','delivering')",
        (retry_at, reason, stamp, run_id))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def reset_delivering(conn: sqlite3.Connection, *, before: str | None = None,
                     commit: bool = True) -> int:
    """Return abandoned/delivering claims to queued (restart recovery)."""
    stamp = now_iso()
    if before is None:
        cur = conn.execute(
            "UPDATE run_deliveries SET status='queued', claimed_at=NULL, "
            "updated_at=? WHERE status='delivering'", (stamp,))
    else:
        cur = conn.execute(
            "UPDATE run_deliveries SET status='queued', claimed_at=NULL, "
            "updated_at=? WHERE status='delivering' "
            "AND (claimed_at IS NULL OR claimed_at < ?)", (stamp, before))
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)


def drop_for_task(conn: sqlite3.Connection, task_id: str, reason: str, *,
                  now: str | None = None, commit: bool = True) -> int:
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='dropped', dropped_reason=?, "
        "next_delivery_at=NULL, claimed_at=NULL, updated_at=? "
        "WHERE task_id=? AND status IN ('queued','delivering')",
        (str(reason or "dropped")[:200], stamp, task_id))
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)


def drop_for_role(conn: sqlite3.Connection, role_slug: str, reason: str, *,
                  now: str | None = None, commit: bool = True) -> int:
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='dropped', dropped_reason=?, "
        "next_delivery_at=NULL, claimed_at=NULL, updated_at=? "
        "WHERE role_slug=? AND status IN ('queued','delivering')",
        (str(reason or "dropped")[:200], stamp, role_slug))
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)


def drop_for_run(conn: sqlite3.Connection, run_id: str, reason: str, *,
                 now: str | None = None, commit: bool = True) -> int:
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='dropped', dropped_reason=?, "
        "next_delivery_at=NULL, claimed_at=NULL, updated_at=? "
        "WHERE run_id=? AND status IN ('queued','delivering')",
        (str(reason or "dropped")[:200], stamp, run_id))
    if commit:
        conn.commit()
    return int(cur.rowcount or 0)


def drop_matching(conn: sqlite3.Connection, *, match, reason: str,
                  role_slug: str | None = None, now: str | None = None,
                  commit: bool = True) -> int:
    """Drop active rows matching a Python predicate (context-reset helpers)."""
    stamp = now or now_iso()
    rows = conn.execute(
        "SELECT * FROM run_deliveries WHERE status IN ('queued','delivering') "
        + ("AND role_slug=? " if role_slug is not None else ""),
        ((role_slug,) if role_slug is not None else ())).fetchall()
    dropped = 0
    for raw in rows:
        row = dict(raw)
        if not match(row):
            continue
        cur = conn.execute(
            "UPDATE run_deliveries SET status='dropped', dropped_reason=?, "
            "next_delivery_at=NULL, claimed_at=NULL, updated_at=? "
            "WHERE id=? AND status IN ('queued','delivering')",
            (str(reason or "dropped")[:200], stamp, row["id"]))
        dropped += int(cur.rowcount or 0)
    if commit and dropped:
        conn.commit()
    return dropped


def epoch_of(stamp: str | None, fallback: float | None = None) -> float:
    """Convert a persisted ISO timestamp to a float epoch for queue aging."""
    parsed = parse_utc(stamp) if stamp else None
    if parsed is not None:
        return parsed.timestamp()
    return time.time() if fallback is None else fallback
