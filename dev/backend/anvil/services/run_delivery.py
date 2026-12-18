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
from . import work_queue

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
    return work_queue.retry_delay_seconds(attempt, base=base, cap=cap)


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
            now: str | None = None, commit: bool = True,
            idempotency_key: str | None = None) -> dict | None:
    """Persist (or coalesce) one queued delivery for ``run_id``.

    Repeated wake/mention/context-return pumps for the same run merge into the
    single active row: the minimum priority wins and the original enqueue time
    is preserved so waiting-age aging is never reset. An explicit
    ``idempotency_key`` is shared across the durable queue contract: a replay
    returns the existing row (even if terminal) instead of creating a new one.
    """
    stamp = now or now_iso()
    key = str(idempotency_key).strip() if idempotency_key else None
    if key:
        existing_key = conn.execute(
            "SELECT * FROM run_deliveries WHERE idempotency_key=? "
            "ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        if existing_key is not None:
            return _row(existing_key)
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
            "stage=COALESCE(?, stage), priority=?, "
            "idempotency_key=COALESCE(idempotency_key, ?), updated_at=? "
            "WHERE id=?",
            (run["role_slug"], run["task_id"],
             _run_cycle(run), _slice_id(run), run["stage"],
             merged_priority, key, stamp, existing["id"]))
        if commit:
            conn.commit()
        return get(conn, run_id)
    row = dict(run)
    max_attempts = max(1, int(getattr(
        config, "DELIVERY_RETRY_MAX_ATTEMPTS", 3) or 3))
    try:
        conn.execute(
            "INSERT INTO run_deliveries "
            "(run_id, role_slug, task_id, slice_key, slice_id, stage, priority, "
            " status, enqueued_at, attempts, next_delivery_at, "
            " next_available_at, max_attempts, idempotency_key, fence, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,0,?,?,?,?,0,?)",
            (run_id, row["role_slug"], row["task_id"], _run_cycle(row),
             _slice_id(row), row.get("stage"),
             _row_priority(priority), QUEUED, stamp, stamp, stamp,
             max_attempts, key, stamp))
    except sqlite3.IntegrityError:
        if key:
            existing_key = conn.execute(
                "SELECT * FROM run_deliveries WHERE idempotency_key=? "
                "ORDER BY id DESC LIMIT 1", (key,)).fetchone()
            if existing_key is not None:
                return _row(existing_key)
        # Concurrent enqueue for the same active run: the partial unique index
        # picked a winner; coalesce onto it instead of failing delivery.
        existing_active = active_for_run(conn, run_id)
        if existing_active is not None:
            return existing_active
        raise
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


def claim_delivery(conn: sqlite3.Connection, run_id: str, *,
                   worker_id: str = "delivery",
                   lease_seconds: float | None = None,
                   now: str | None = None,
                   respect_due: bool = True,
                   commit: bool = True) -> work_queue.Claim | None:
    """Claim the active delivery row through the unified work-queue contract."""
    row = active_for_run(conn, run_id)
    if row is None:
        return None
    return work_queue.claim_item(
        conn, work_queue.QUEUE_DELIVERY, row["id"], worker_id=worker_id,
        lease_seconds=lease_seconds, now=now, respect_due=respect_due,
        commit=commit)


def claim_delivering(conn: sqlite3.Connection, run_id: str, *,
                     now: str | None = None,
                     commit: bool = True,
                     worker_id: str = "delivery",
                     lease_seconds: float | None = None) -> int | None:
    """Claim the active queued row as a delivery attempt; return its attempt no."""
    # Legacy direct claim API keeps its historical behaviour (callers such as
    # reconcile already gate ``next_delivery_at`` themselves).
    claim = claim_delivery(
        conn, run_id, worker_id=worker_id, lease_seconds=lease_seconds,
        now=now, respect_due=False, commit=commit)
    return claim.attempt if claim is not None else None


def mark_delivering(conn: sqlite3.Connection, run_id: str, *,
                    now: str | None = None,
                    commit: bool = True) -> bool:
    """Claim the active queued row as an actual delivery attempt."""
    return claim_delivering(
        conn, run_id, now=now, commit=commit) is not None


def heartbeat_delivery(
    conn: sqlite3.Connection,
    claim_or_run_id: work_queue.Claim | str,
    *,
    claim_token: str | None = None,
    fence: int | None = None,
    lease_seconds: float | None = None,
    now: str | None = None,
    commit: bool = True,
) -> work_queue.Claim:
    """Extend a delivery claim's lease (accepts a Claim or run id + credentials)."""
    if isinstance(claim_or_run_id, work_queue.Claim):
        return work_queue.heartbeat(
            conn, claim_or_run_id, lease_seconds=lease_seconds, now=now,
            commit=commit)
    row = active_for_run(conn, str(claim_or_run_id))
    if row is None:
        raise work_queue.ClaimLostError(
            f"work_queue_claim_lost: delivery {claim_or_run_id} missing")
    return work_queue.heartbeat(
        conn, work_queue.QUEUE_DELIVERY, row["id"], claim_token=claim_token,
        fence=fence, lease_seconds=lease_seconds, now=now, commit=commit)


def claim_still_active(conn: sqlite3.Connection, run_id: str,
                       claim: work_queue.Claim | None) -> bool:
    """True when ``claim`` still owns the active delivery row (token/fence)."""
    if claim is None:
        return True
    row = active_for_run(conn, run_id)
    if row is None:
        return False
    if str(row.get("status")) != DELIVERING:
        return False
    if str(row.get("claim_token") or "") != str(claim.claim_token):
        return False
    if int(row.get("fence") or 0) != int(claim.fence):
        return False
    expires = row.get("lease_expires_at")
    if expires and parse_utc(expires) is not None:
        now_dt = parse_utc(now_iso())
        if now_dt is not None and parse_utc(expires) <= now_dt:
            return False
    return True


def _active_delivery_id(conn: sqlite3.Connection, run_id: str) -> int | None:
    row = active_for_run(conn, run_id)
    return int(row["id"]) if row is not None else None


def _has_claim_credentials(claim: work_queue.Claim | None,
                           claim_token: str | None) -> bool:
    return claim is not None or claim_token is not None


def mark_delivered(conn: sqlite3.Connection, run_id: str, *,
                   now: str | None = None,
                   commit: bool = True,
                   claim: work_queue.Claim | None = None,
                   claim_token: str | None = None,
                   fence: int | None = None) -> bool:
    stamp = now or now_iso()
    if _has_claim_credentials(claim, claim_token):
        row_id = _active_delivery_id(conn, run_id)
        if row_id is None:
            return False
        try:
            work_queue.complete(
                conn, work_queue.QUEUE_DELIVERY, row_id, claim=claim,
                claim_token=claim_token, fence=fence, status=DELIVERED,
                values={
                    "delivered_at": stamp,
                    "next_delivery_at": None,
                    "next_available_at": None,
                    "claimed_at": None,
                }, now=stamp, commit=commit)
        except work_queue.ClaimLostError:
            return False
        return True
    cur = conn.execute(
        "UPDATE run_deliveries SET status='delivered', delivered_at=?, "
        "next_delivery_at=NULL, next_available_at=NULL, claimed_at=NULL, "
        "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
        "fence=COALESCE(fence,0)+1, updated_at=? "
        "WHERE run_id=? AND status IN ('queued','delivering')",
        (stamp, stamp, run_id))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def mark_dropped(conn: sqlite3.Connection, run_id: str, reason: str, *,
                 now: str | None = None,
                 commit: bool = True,
                 claim: work_queue.Claim | None = None,
                 claim_token: str | None = None,
                 fence: int | None = None) -> bool:
    stamp = now or now_iso()
    if _has_claim_credentials(claim, claim_token):
        row_id = _active_delivery_id(conn, run_id)
        if row_id is None:
            return False
        try:
            work_queue.complete(
                conn, work_queue.QUEUE_DELIVERY, row_id, claim=claim,
                claim_token=claim_token, fence=fence, status=DROPPED,
                error=str(reason or "dropped")[:200],
                values={
                    "next_delivery_at": None,
                    "next_available_at": None,
                    "claimed_at": None,
                }, now=stamp, commit=commit)
        except work_queue.ClaimLostError:
            return False
        return True
    cur = conn.execute(
        "UPDATE run_deliveries SET status='dropped', dropped_reason=?, "
        "next_delivery_at=NULL, next_available_at=NULL, claimed_at=NULL, "
        "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
        "fence=COALESCE(fence,0)+1, updated_at=? "
        "WHERE run_id=? AND status IN ('queued','delivering')",
        (str(reason or "dropped")[:200], stamp, run_id))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def release(conn: sqlite3.Connection, run_id: str, *, retry_at: str | None,
            reason: str | None = None, now: str | None = None,
            commit: bool = True,
            claim: work_queue.Claim | None = None,
            claim_token: str | None = None,
            fence: int | None = None) -> bool:
    """Return an in-flight row to queued with its next deliverable time."""
    stamp = now or now_iso()
    if _has_claim_credentials(claim, claim_token):
        row_id = _active_delivery_id(conn, run_id)
        if row_id is None:
            return False
        try:
            work_queue.requeue(
                conn, work_queue.QUEUE_DELIVERY, row_id, claim=claim,
                claim_token=claim_token, fence=fence, reason=reason,
                next_available_at=retry_at,
                values={"next_delivery_at": retry_at},
                now=stamp, commit=commit)
        except work_queue.ClaimLostError:
            return False
        return True
    cur = conn.execute(
        "UPDATE run_deliveries SET status='queued', claimed_at=NULL, "
        "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
        "fence=COALESCE(fence,0)+1, "
        "next_delivery_at=?, next_available_at=?, "
        "dropped_reason=COALESCE(?, dropped_reason), "
        "updated_at=? WHERE run_id=? AND status IN ('queued','delivering')",
        (retry_at, retry_at, reason, stamp, run_id))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def reconcile_expired(conn: sqlite3.Connection, *, now: str | None = None,
                      before: str | None = None, force: bool = False,
                      commit: bool = True) -> dict:
    """Reclaim expired (or forced) delivery claims through the shared contract."""
    return work_queue.reconcile_expired(
        conn, work_queue.QUEUE_DELIVERY, now=now, before=before, force=force,
        commit=commit)


def reset_delivering(conn: sqlite3.Connection, *, before: str | None = None,
                     now: str | None = None,
                     commit: bool = True) -> int:
    """Return abandoned/delivering claims to queued (restart recovery)."""
    report = reconcile_expired(
        conn, now=now or now_iso(), before=before,
        force=before is None, commit=commit)
    return int(report.get("requeued") or 0)


def drop_for_task(conn: sqlite3.Connection, task_id: str, reason: str, *,
                  now: str | None = None, commit: bool = True) -> int:
    stamp = now or now_iso()
    cur = conn.execute(
        "UPDATE run_deliveries SET status='dropped', dropped_reason=?, "
        "next_delivery_at=NULL, next_available_at=NULL, claimed_at=NULL, "
        "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
        "fence=COALESCE(fence,0)+1, updated_at=? "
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
        "next_delivery_at=NULL, next_available_at=NULL, claimed_at=NULL, "
        "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
        "fence=COALESCE(fence,0)+1, updated_at=? "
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
        "next_delivery_at=NULL, next_available_at=NULL, claimed_at=NULL, "
        "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
        "fence=COALESCE(fence,0)+1, updated_at=? "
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
            "next_delivery_at=NULL, next_available_at=NULL, claimed_at=NULL, "
            "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
            "fence=COALESCE(fence,0)+1, updated_at=? "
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
