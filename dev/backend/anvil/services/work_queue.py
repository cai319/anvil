"""Unified durable work queue/worker contract (#487).

Background jobs (``background_jobs``), persisted run deliveries
(``run_deliveries``) and cross-process wake requests (``wake_requests``) are
all durable work queues. They keep their authoritative tables, status
vocabularies and domain semantics, but share the reliability contract in this
module:

* **claim token** – a per-attempt opaque capability written on claim;
* **fence** – a monotonic per-row integer incremented on every claim; stale
  owners are rejected by heartbeat/complete/requeue/fail;
* **heartbeat + lease** – claims carry ``heartbeat_at`` and
  ``lease_expires_at``; workers extend the lease and expired claims are
  reclaimed;
* **retry** – failed attempts requeue with exponential backoff until
  ``max_attempts`` is exhausted, then become terminal;
* **idempotency key** – dedupe key column (unique where non-null) so duplicate
  submissions coalesce instead of executing twice.

The scheduler only runs periodic reconciliation (:func:`reconcile_all`); queue
consumers never implement their own lease/retry recovery. Transactions are
owned by callers through the ``commit`` flag (default true for standalone
service calls, false inside scheduler phases).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .. import config
from .. import util

QUEUE_BACKGROUND = "background_jobs"
QUEUE_DELIVERY = "run_deliveries"
QUEUE_WAKE = "wake_requests"

QUEUE_NAMES = (QUEUE_BACKGROUND, QUEUE_DELIVERY, QUEUE_WAKE)


class WorkQueueError(RuntimeError):
    """Base error for durable work queue contract violations."""


class QueueFullError(WorkQueueError):
    """Raised when a bounded queue refuses new work."""


class ClaimLostError(util.ConflictError):
    """The caller no longer owns the claim (token/fence/status mismatch)."""


class LeaseExpiredError(ClaimLostError):
    """The caller's lease elapsed before the operation completed."""


class UnknownQueue(WorkQueueError):
    """Raised for an unknown queue name."""


@dataclass(frozen=True)
class QueueContract:
    """Table and status mapping for one durable queue."""

    name: str
    table: str
    id_column: str
    id_kind: str
    queued_status: str
    claimed_status: str
    completed_status: str
    failed_status: str
    terminal_statuses: tuple[str, ...]
    default_max_attempts: int
    claimed_at_column: str | None
    next_column: str
    error_column: str | None
    finished_column: str | None
    result_column: str | None
    bump_attempts_on_reclaim: bool = False
    order_by: str = ""
    reclaim_conflict_status: str = "failed"


@dataclass(frozen=True)
class Claim:
    """One active worker claim over a durable work item."""

    queue: str
    item_id: str
    claim_token: str
    fence: int
    worker_id: str
    attempt: int
    lease_seconds: float
    heartbeat_at: str
    lease_expires_at: str

    def as_dict(self) -> dict:
        return {
            "queue": self.queue,
            "item_id": self.item_id,
            "claim_token": self.claim_token,
            "fence": self.fence,
            "worker_id": self.worker_id,
            "attempt": self.attempt,
            "lease_seconds": self.lease_seconds,
            "heartbeat_at": self.heartbeat_at,
            "lease_expires_at": self.lease_expires_at,
        }


CONTRACTS: dict[str, QueueContract] = {
    QUEUE_BACKGROUND: QueueContract(
        name=QUEUE_BACKGROUND,
        table="background_jobs",
        id_column="id",
        id_kind="text",
        queued_status="queued",
        claimed_status="running",
        completed_status="succeeded",
        failed_status="failed",
        terminal_statuses=("succeeded", "failed", "timed_out", "canceled"),
        default_max_attempts=1,
        claimed_at_column=None,
        next_column="next_available_at",
        error_column="error",
        finished_column="finished_at",
        result_column="result_json",
        order_by="created_at ASC, id ASC",
        reclaim_conflict_status="failed",
    ),
    QUEUE_DELIVERY: QueueContract(
        name=QUEUE_DELIVERY,
        table="run_deliveries",
        id_column="id",
        id_kind="int",
        queued_status="queued",
        claimed_status="delivering",
        completed_status="delivered",
        failed_status="dropped",
        terminal_statuses=("delivered", "dropped"),
        default_max_attempts=3,
        claimed_at_column="claimed_at",
        next_column="next_delivery_at",
        error_column="dropped_reason",
        finished_column=None,
        result_column=None,
        order_by="priority ASC, enqueued_at ASC, id ASC",
        reclaim_conflict_status="dropped",
    ),
    QUEUE_WAKE: QueueContract(
        name=QUEUE_WAKE,
        table="wake_requests",
        id_column="id",
        id_kind="int",
        queued_status="pending",
        claimed_status="processing",
        completed_status="done",
        failed_status="failed",
        terminal_statuses=("done", "skipped", "failed"),
        default_max_attempts=24,
        claimed_at_column="claimed_at",
        next_column="next_available_at",
        error_column="detail",
        finished_column=None,
        result_column=None,
        bump_attempts_on_reclaim=True,
        order_by="id ASC",
        reclaim_conflict_status="skipped",
    ),
}


def contract(queue: str) -> QueueContract:
    try:
        return CONTRACTS[str(queue)]
    except KeyError as exc:
        raise UnknownQueue(f"unknown durable work queue: {queue!r}") from exc


def default_lease_seconds(queue: str) -> float:
    if queue == QUEUE_WAKE:
        return max(1.0, float(getattr(
            config, "WAKE_REQUEST_LEASE_SECONDS", 120.0) or 120.0))
    if queue == QUEUE_DELIVERY:
        return max(1.0, float(getattr(
            config, "DELIVERY_CLAIM_TTL_SECONDS",
            getattr(config, "WORK_QUEUE_LEASE_SECONDS", 60.0)) or 60.0))
    return max(1.0, float(getattr(
        config, "WORK_QUEUE_LEASE_SECONDS", 60.0) or 60.0))


def default_max_attempts(queue: str) -> int:
    if queue == QUEUE_BACKGROUND:
        return 1
    if queue == QUEUE_DELIVERY:
        return max(1, int(getattr(
            config, "DELIVERY_RETRY_MAX_ATTEMPTS", 3) or 3))
    if queue == QUEUE_WAKE:
        return max(1, int(getattr(
            config, "WAKE_REQUEST_MAX_ATTEMPTS", 24) or 24))
    return 1


# ---------------------------------------------------------------------------
# Time / backoff helpers
# ---------------------------------------------------------------------------


def _now(now: str | None) -> str:
    return str(now) if now else util.now_iso()


def _now_dt(now: str | None) -> datetime:
    stamp = util.parse_utc(now) if now else util.now_utc()
    return stamp or util.now_utc()


def _add_seconds(stamp: str, seconds: float) -> str:
    return (_now_dt(stamp) + timedelta(seconds=max(0.0, float(seconds)))).isoformat()


def retry_delay_seconds(attempt: int, *, base: float, cap: float) -> float:
    """Exponential backoff shared by every durable queue."""
    base = max(0.0, float(base or 0.0))
    cap = max(base, float(cap if cap is not None else base))
    step = max(1, int(attempt or 1))
    return min(cap, base * (2 ** max(0, step - 1)))


def next_retry_at(attempt: int, *, base: float, cap: float,
                  now: str | None = None) -> str:
    return _add_seconds(_now(now), retry_delay_seconds(attempt, base=base, cap=cap))


def _time_offset(earlier: str | None, later: str | None) -> float:
    """Signed seconds from ``earlier`` to ``later`` (negative = earlier is future)."""
    if not earlier or not later:
        return 0.0
    a = util.parse_utc(earlier)
    b = util.parse_utc(later)
    if a is None or b is None:
        return 0.0
    return (b - a).total_seconds()


def _parse_seconds_between(earlier: str | None, later: str | None) -> float:
    return max(0.0, _time_offset(earlier, later))


# ---------------------------------------------------------------------------
# SQL helpers
# ---------------------------------------------------------------------------


def _id_value(c: QueueContract, item_id: Any) -> Any:
    if c.id_kind == "int":
        return int(item_id)
    return str(item_id)


def _row(c: QueueContract, item_id: Any, conn: sqlite3.Connection):
    return conn.execute(
        f"SELECT * FROM {c.table} WHERE {c.id_column}=?",
        (_id_value(c, item_id),)).fetchone()


def _claim_from_row(c: QueueContract, row, *, lease_seconds: float,
                    worker_id: str = "") -> Claim:
    d = dict(row)
    return Claim(
        queue=c.name,
        item_id=str(d[c.id_column]),
        claim_token=str(d.get("claim_token") or ""),
        fence=int(d.get("fence") or 0),
        worker_id=str(worker_id or ""),
        attempt=int(d.get("attempts") or 0),
        lease_seconds=float(lease_seconds),
        heartbeat_at=str(d.get("heartbeat_at") or ""),
        lease_expires_at=str(d.get("lease_expires_at") or ""),
    )


def _next_write_columns(c: QueueContract) -> list[str]:
    cols = ["next_available_at"]
    if c.next_column != "next_available_at":
        cols.append(c.next_column)
    return cols


def _next_where(c: QueueContract) -> str:
    # Prefer the domain/legacy column when both exist (tests and older writers
    # update ``next_delivery_at`` directly); fall back to the canonical one.
    if c.next_column != "next_available_at":
        return f"COALESCE({c.next_column}, next_available_at, enqueued_at)"
    return "COALESCE(next_available_at, created_at)"


def _due_clause(c: QueueContract, param: str = "?") -> str:
    return f"julianday({_next_where(c)}) <= julianday({param})"


def _expired_clause(alias: str = "") -> str:
    col = f"{alias}lease_expires_at" if alias else "lease_expires_at"
    return f"({col} IS NULL OR julianday({col}) <= julianday(?))"


# ---------------------------------------------------------------------------
# Claim / heartbeat / complete / requeue / fail
# ---------------------------------------------------------------------------


def _coerce_claim(
    queue_or_claim: str | Claim,
    item_id: Any = None,
    *,
    claim: Claim | None = None,
    claim_token: str | None = None,
    fence: int | None = None,
) -> tuple[str, Any, str, int | None]:
    if isinstance(queue_or_claim, Claim):
        claim = claim or queue_or_claim
    if claim is not None:
        return (claim.queue, claim.item_id, claim.claim_token, claim.fence)
    queue = str(queue_or_claim)
    if claim_token is None:
        raise ClaimLostError("work_queue_claim_required: claim token is required")
    return (queue, item_id, str(claim_token), fence)


def claim_next(
    conn: sqlite3.Connection,
    queue: str,
    *,
    worker_id: str = "worker",
    lease_seconds: float | None = None,
    now: str | None = None,
    limit: int = 1,
    extra_where: str | None = None,
    extra_params: tuple[Any, ...] = (),
    commit: bool = True,
) -> Claim | None:
    """Atomically claim the next due queued (or lease-expired) item."""
    c = contract(queue)
    stamp = _now(now)
    seconds = float(lease_seconds if lease_seconds is not None
                    else default_lease_seconds(queue))
    due = _due_clause(c)
    select_sql = (
        f"SELECT * FROM {c.table} WHERE ("
        f"(status=? AND {due}) OR "
        f"(status=? AND {_expired_clause()})"
        f"){(' AND ' + extra_where) if extra_where else ''} "
        f"ORDER BY {c.order_by} LIMIT ?"
    )
    for _ in range(max(1, int(limit or 1)) + 8):
        rows = conn.execute(
            select_sql,
            (c.queued_status, stamp, c.claimed_status, stamp,
             *extra_params, max(1, int(limit or 1)))).fetchall()
        if not rows:
            break
        for raw in rows:
            row = dict(raw)
            expected_status = str(row["status"])
            expected_fence = int(row["fence"] or 0)
            if expected_status == c.claimed_status:
                expires = row.get("lease_expires_at")
                if expires and _time_offset(expires, stamp) < 0:
                    # A future lease is not claimable.
                    continue
            claim = _try_claim_row(
                conn, c, row, expected_status=expected_status,
                expected_fence=expected_fence, worker_id=worker_id,
                lease_seconds=seconds, now=stamp)
            if claim is not None:
                if commit:
                    conn.commit()
                return claim
    if commit:
        conn.commit()
    return None


def _try_claim_row(
    conn: sqlite3.Connection,
    c: QueueContract,
    row: dict,
    *,
    expected_status: str,
    expected_fence: int,
    worker_id: str,
    lease_seconds: float,
    now: str,
    force: bool = False,
    respect_due: bool = True,
) -> Claim | None:
    token = util.new_id()
    fence = expected_fence + 1
    expires = _add_seconds(now, lease_seconds)
    sets = [
        "status=?", "attempts=COALESCE(attempts,0)+1", "fence=?",
        "claim_token=?", "heartbeat_at=?", "lease_expires_at=?",
        "updated_at=?",
    ]
    params: list[Any] = [
        c.claimed_status, fence, token, now, expires, now,
    ]
    if c.claimed_at_column:
        sets.append(f"{c.claimed_at_column}=?")
        params.append(now)
    curved = (
        f"WHERE {c.id_column}=? AND status=? AND COALESCE(fence,0)=? "
    )
    params.extend([
        row[c.id_column], expected_status, expected_fence,
    ])
    if not force:
        curved += f" AND (status<>? OR {_expired_clause()})"
        params.extend([c.claimed_status, now])
    if expected_status == c.queued_status and not force and respect_due:
        # Queued rows must still be due at claim time (CAS against a concurrent
        # reschedule/defer).
        curved += f" AND {_due_clause(c)}"
        params.append(now)
    cur = conn.execute(
        f"UPDATE {c.table} SET {', '.join(sets)} {curved}", params)
    if cur.rowcount != 1:
        return None
    fresh = _row(c, row[c.id_column], conn)
    # worker_id is not persisted separately; the claim token identifies owner.
    return _claim_from_row(
        c, fresh, lease_seconds=lease_seconds, worker_id=worker_id)


def claim_item(
    conn: sqlite3.Connection,
    queue: str,
    item_id: Any,
    *,
    worker_id: str = "worker",
    lease_seconds: float | None = None,
    now: str | None = None,
    force: bool = False,
    respect_due: bool = True,
    commit: bool = True,
) -> Claim | None:
    """Claim one specific item if queued/due or lease-expired (or ``force``)."""
    c = contract(queue)
    stamp = _now(now)
    seconds = float(lease_seconds if lease_seconds is not None
                    else default_lease_seconds(queue))
    raw = _row(c, item_id, conn)
    if raw is None:
        return None
    row = dict(raw)
    status = str(row["status"])
    if status == c.queued_status:
        next_at = row.get(c.next_column) or row.get("next_available_at") \
            or row.get("created_at") or row.get("enqueued_at")
        if respect_due and not force and next_at and _time_offset(next_at, stamp) < 0:
            if commit:
                conn.commit()
            return None
    elif status == c.claimed_status:
        expires = row.get("lease_expires_at")
        if not force and expires and _time_offset(expires, stamp) < 0:
            if commit:
                conn.commit()
            return None
    else:
        if commit:
            conn.commit()
        return None
    claim = _try_claim_row(
        conn, c, row, expected_status=status,
        expected_fence=int(row["fence"] or 0), worker_id=worker_id,
        lease_seconds=seconds, now=stamp, force=force,
        respect_due=respect_due)
    if commit:
        conn.commit()
    return claim


def _validate_claim_row(
    conn: sqlite3.Connection,
    queue: str,
    item_id: Any,
    claim_token: str,
    fence: int | None,
    now: str,
    *,
    require_unexpired: bool = True,
) -> dict:
    c = contract(queue)
    raw = _row(c, item_id, conn)
    if raw is None:
        raise ClaimLostError(f"work_queue_claim_lost: {queue} item {item_id} missing")
    row = dict(raw)
    token = str(row.get("claim_token") or "")
    row_fence = int(row.get("fence") or 0)
    if (str(row["status"]) != c.claimed_status or not token
            or token != str(claim_token)
            or (fence is not None and int(fence) != row_fence)):
        raise ClaimLostError(
            f"work_queue_fenced: {queue} item {item_id} claim token/fence mismatch")
    if require_unexpired:
        expires = row.get("lease_expires_at")
        if expires and _time_offset(expires, now) >= 0:
            raise LeaseExpiredError(
                f"work_queue_lease_expired: {queue} item {item_id} lease expired at {expires}")
    return row


def heartbeat(
    conn: sqlite3.Connection,
    queue_or_claim: str | Claim,
    item_id: Any = None,
    *,
    claim: Claim | None = None,
    claim_token: str | None = None,
    fence: int | None = None,
    lease_seconds: float | None = None,
    now: str | None = None,
    commit: bool = True,
) -> Claim:
    """Extend an active claim's lease; fenced stale owners are rejected."""
    queue, resolved_id, token, expected_fence = _coerce_claim(
        queue_or_claim, item_id, claim=claim, claim_token=claim_token,
        fence=fence)
    c = contract(queue)
    stamp = _now(now)
    seconds = float(lease_seconds if lease_seconds is not None
                    else default_lease_seconds(queue))
    row = _validate_claim_row(
        conn, queue, resolved_id, token, expected_fence, stamp)
    expires = _add_seconds(stamp, seconds)
    cur = conn.execute(
        f"UPDATE {c.table} SET heartbeat_at=?, lease_expires_at=?, updated_at=? "
        f"WHERE {c.id_column}=? AND status=? AND claim_token=? AND fence=? "
        f"AND (lease_expires_at IS NULL OR julianday(lease_expires_at) > julianday(?))",
        (stamp, expires, stamp, _id_value(c, resolved_id),
         c.claimed_status, token, int(row["fence"]), stamp))
    if cur.rowcount != 1:
        raise LeaseExpiredError(
            f"work_queue_lease_expired: {queue} item {resolved_id} lease expired")
    if commit:
        conn.commit()
    fresh = _row(c, resolved_id, conn)
    claim_view = _claim_from_row(c, fresh, lease_seconds=seconds)
    return Claim(
        queue=claim_view.queue, item_id=claim_view.item_id,
        claim_token=claim_view.claim_token, fence=claim_view.fence,
        worker_id=str((claim.worker_id if claim else queue_or_claim.worker_id
                       if isinstance(queue_or_claim, Claim) else "worker")),
        attempt=claim_view.attempt, lease_seconds=seconds,
        heartbeat_at=claim_view.heartbeat_at,
        lease_expires_at=claim_view.lease_expires_at)


def _apply_values(
    c: QueueContract,
    sets: list[str],
    params: list[Any],
    values: dict[str, Any] | None,
) -> None:
    for key, value in (values or {}).items():
        sets.append(f"{key}=?")
        params.append(value)


def complete(
    conn: sqlite3.Connection,
    queue_or_claim: str | Claim,
    item_id: Any = None,
    *,
    claim: Claim | None = None,
    claim_token: str | None = None,
    fence: int | None = None,
    status: str | None = None,
    result: Any = None,
    error: str | None = None,
    values: dict[str, Any] | None = None,
    now: str | None = None,
    commit: bool = True,
) -> dict:
    """Complete a claimed item with CAS on claim token + fence + lease."""
    queue, resolved_id, token, expected_fence = _coerce_claim(
        queue_or_claim, item_id, claim=claim, claim_token=claim_token,
        fence=fence)
    c = contract(queue)
    stamp = _now(now)
    row = _validate_claim_row(
        conn, queue, resolved_id, token, expected_fence, stamp)
    target_status = str(status or c.completed_status)
    sets = [
        "status=?", "claim_token=NULL", "heartbeat_at=NULL",
        "lease_expires_at=NULL", "updated_at=?",
    ]
    params: list[Any] = [target_status, stamp]
    if c.claimed_at_column and (
            not values or c.claimed_at_column not in values):
        sets.append(f"{c.claimed_at_column}=NULL")
    if c.finished_column:
        sets.append(f"{c.finished_column}=?")
        params.append(stamp)
    if c.result_column:
        sets.append(f"{c.result_column}=?")
        params.append(json.dumps(result, ensure_ascii=False, default=str)
                      if result is not None else None)
    if error is not None and c.error_column:
        sets.append(f"{c.error_column}=?")
        params.append(str(error)[:500])
    _apply_values(c, sets, params, values)
    params.extend([
        _id_value(c, resolved_id), c.claimed_status, token,
        int(row["fence"]), stamp,
    ])
    cur = conn.execute(
        f"UPDATE {c.table} SET {', '.join(sets)} "
        f"WHERE {c.id_column}=? AND status=? AND claim_token=? AND fence=? "
        f"AND (lease_expires_at IS NULL OR julianday(lease_expires_at) > julianday(?))",
        params)
    if cur.rowcount != 1:
        raise LeaseExpiredError(
            f"work_queue_lease_expired: {queue} item {resolved_id} changed")
    if commit:
        conn.commit()
    return dict(_row(c, resolved_id, conn))


def requeue(
    conn: sqlite3.Connection,
    queue_or_claim: str | Claim,
    item_id: Any = None,
    *,
    claim: Claim | None = None,
    claim_token: str | None = None,
    fence: int | None = None,
    reason: str | None = None,
    next_available_at: str | None = None,
    values: dict[str, Any] | None = None,
    now: str | None = None,
    commit: bool = True,
) -> dict:
    """Return a claimed item to queued state without consuming more attempts."""
    queue, resolved_id, token, expected_fence = _coerce_claim(
        queue_or_claim, item_id, claim=claim, claim_token=claim_token,
        fence=fence)
    c = contract(queue)
    stamp = _now(now)
    row = _validate_claim_row(
        conn, queue, resolved_id, token, expected_fence, stamp)
    due_at = str(next_available_at) if next_available_at else stamp
    sets = [
        "status=?", "claim_token=NULL", "heartbeat_at=NULL",
        "lease_expires_at=NULL", "updated_at=?",
    ]
    params: list[Any] = [c.queued_status, stamp]
    if c.claimed_at_column and (
            not values or c.claimed_at_column not in values):
        sets.append(f"{c.claimed_at_column}=NULL")
    for col in _next_write_columns(c):
        sets.append(f"{col}=?")
        params.append(due_at)
    if reason is not None and c.error_column:
        sets.append(f"{c.error_column}=?")
        params.append(str(reason)[:500])
    _apply_values(c, sets, params, values)
    params.extend([
        _id_value(c, resolved_id), c.claimed_status, token,
        int(row["fence"]), stamp,
    ])
    cur = conn.execute(
        f"UPDATE {c.table} SET {', '.join(sets)} "
        f"WHERE {c.id_column}=? AND status=? AND claim_token=? AND fence=? "
        f"AND (lease_expires_at IS NULL OR julianday(lease_expires_at) > julianday(?))",
        params)
    if cur.rowcount != 1:
        raise LeaseExpiredError(
            f"work_queue_lease_expired: {queue} item {resolved_id} changed")
    if commit:
        conn.commit()
    return dict(_row(c, resolved_id, conn))


def fail(
    conn: sqlite3.Connection,
    queue_or_claim: str | Claim,
    item_id: Any = None,
    *,
    claim: Claim | None = None,
    claim_token: str | None = None,
    fence: int | None = None,
    error: str,
    retryable: bool = True,
    max_attempts: int | None = None,
    retry_base: float | None = None,
    retry_cap: float | None = None,
    terminal_status: str | None = None,
    values: dict[str, Any] | None = None,
    now: str | None = None,
    commit: bool = True,
) -> dict:
    """Record a failed attempt: requeue with backoff or mark terminal failed."""
    queue, resolved_id, token, expected_fence = _coerce_claim(
        queue_or_claim, item_id, claim=claim, claim_token=claim_token,
        fence=fence)
    c = contract(queue)
    stamp = _now(now)
    row = _validate_claim_row(
        conn, queue, resolved_id, token, expected_fence, stamp)
    attempts = int(row.get("attempts") or 0)
    limit = max_attempts if max_attempts is not None else (
        int(row.get("max_attempts") or 0) or default_max_attempts(queue))
    limit = max(1, int(limit))
    retry = bool(retryable) and attempts < limit
    if retry:
        base = float(retry_base if retry_base is not None else getattr(
            config, "WORK_QUEUE_RETRY_BACKOFF_SECONDS", 1.0) or 1.0)
        cap = float(retry_cap if retry_cap is not None else max(base, 600.0))
        due = next_retry_at(attempts, base=base, cap=cap, now=stamp)
        return requeue(
            conn, queue, resolved_id, claim_token=token,
            fence=int(row["fence"]), reason=error,
            next_available_at=due, values=values, now=stamp, commit=commit)
    target_status = str(terminal_status or c.failed_status)
    sets = [
        "status=?", "claim_token=NULL", "heartbeat_at=NULL",
        "lease_expires_at=NULL", "updated_at=?",
    ]
    params: list[Any] = [target_status, stamp]
    if c.claimed_at_column:
        sets.append(f"{c.claimed_at_column}=NULL")
    if c.finished_column:
        sets.append(f"{c.finished_column}=?")
        params.append(stamp)
    if c.error_column:
        sets.append(f"{c.error_column}=?")
        params.append(str(error)[:500])
    _apply_values(c, sets, params, values)
    params.extend([
        _id_value(c, resolved_id), c.claimed_status, token,
        int(row["fence"]), stamp,
    ])
    cur = conn.execute(
        f"UPDATE {c.table} SET {', '.join(sets)} "
        f"WHERE {c.id_column}=? AND status=? AND claim_token=? AND fence=? "
        f"AND (lease_expires_at IS NULL OR julianday(lease_expires_at) > julianday(?))",
        params)
    if cur.rowcount != 1:
        raise LeaseExpiredError(
            f"work_queue_lease_expired: {queue} item {resolved_id} changed")
    if commit:
        conn.commit()
    return dict(_row(c, resolved_id, conn))


# ---------------------------------------------------------------------------
# Reconciliation / observability
# ---------------------------------------------------------------------------


def reconcile_expired(
    conn: sqlite3.Connection,
    queue: str,
    *,
    now: str | None = None,
    before: str | None = None,
    force: bool = False,
    commit: bool = True,
) -> dict:
    """Reclaim expired (or ``force``d) claims back to queued state.

    Returns ``{"requeued": n, "superseded": m}``. A claim whose requeue would
    violate a partial unique constraint (wake pending dedupe) is superseded and
    closed instead of blocking recovery of other rows.
    """
    c = contract(queue)
    stamp = _now(now)
    clauses = ["status=?"]
    params: list[Any] = [c.claimed_status]
    if not force:
        if before and c.claimed_at_column:
            # Legacy/before-style reconciliation: a lease (when present) is
            # authoritative; unleased legacy claims use claimed_at/created_at.
            stale_parts = [
                "(lease_expires_at IS NOT NULL AND julianday(lease_expires_at) <= julianday(?))",
                f"(lease_expires_at IS NULL AND {c.claimed_at_column} IS NOT NULL "
                f"AND julianday({c.claimed_at_column}) < julianday(?))",
            ]
            stale_params: list[Any] = [stamp, before]
            if c.name == QUEUE_WAKE:
                stale_parts.append(
                    "(lease_expires_at IS NULL AND claimed_at IS NULL "
                    "AND julianday(created_at) < julianday(?))")
                stale_params.append(before)
            else:
                stale_parts.append(
                    "(lease_expires_at IS NULL AND claimed_at IS NULL)")
        else:
            stale_parts = [_expired_clause()]
            stale_params = [stamp]
        clauses.append("(" + " OR ".join(stale_parts) + ")")
        params.extend(stale_params)
    rows = conn.execute(
        f"SELECT * FROM {c.table} WHERE {' AND '.join(clauses)} "
        f"ORDER BY {c.order_by}", params).fetchall()
    requeued = 0
    superseded = 0
    for raw in rows:
        row = dict(raw)
        sets = [
            "status=?", "claim_token=NULL", "heartbeat_at=NULL",
            "lease_expires_at=NULL", "updated_at=?",
        ]
        uparams: list[Any] = [c.queued_status, stamp]
        if c.claimed_at_column:
            sets.append(f"{c.claimed_at_column}=NULL")
        for col in _next_write_columns(c):
            sets.append(f"{col}=COALESCE({col}, ?)")
            uparams.append(stamp)
        if c.bump_attempts_on_reclaim:
            sets.append("attempts=COALESCE(attempts,0)+1")
        uparams.extend([
            _id_value(c, row[c.id_column]), c.claimed_status,
            int(row["fence"] or 0),
        ])
        try:
            cur = conn.execute(
                f"UPDATE {c.table} SET {', '.join(sets)} "
                f"WHERE {c.id_column}=? AND status=? AND COALESCE(fence,0)=?",
                uparams)
        except sqlite3.IntegrityError:
            # Newer pending work superseded this claim (wake target dedupe).
            ssets = [
                "status=?", "claim_token=NULL", "heartbeat_at=NULL",
                "lease_expires_at=NULL", "updated_at=?",
            ]
            sparams: list[Any] = [c.reclaim_conflict_status, stamp]
            if c.error_column:
                ssets.append(f"{c.error_column}=?")
                sparams.append("superseded by newer pending request")
            sparams.extend([
                _id_value(c, row[c.id_column]), c.claimed_status,
                int(row["fence"] or 0),
            ])
            conn.execute(
                f"UPDATE {c.table} SET {', '.join(ssets)} "
                f"WHERE {c.id_column}=? AND status=? AND COALESCE(fence,0)=?",
                sparams)
            superseded += 1
            continue
        if cur.rowcount:
            requeued += 1
    if commit:
        conn.commit()
    return {"requeued": requeued, "superseded": superseded}


def reconcile_all(
    conn: sqlite3.Connection,
    *,
    now: str | None = None,
    force: bool = False,
    commit: bool = True,
) -> dict[str, dict]:
    """Reconcile every durable queue (scheduler periodic reconcile seam)."""
    stamp = _now(now)
    out: dict[str, dict] = {}
    for name in QUEUE_NAMES:
        try:
            out[name] = reconcile_expired(
                conn, name, now=stamp, force=force, commit=False)
        except sqlite3.OperationalError:
            out[name] = {"requeued": 0, "superseded": 0, "skipped": True}
    if commit:
        conn.commit()
    return out


def queue_stats(
    conn: sqlite3.Connection,
    queue: str,
    *,
    now: str | None = None,
) -> dict:
    """Read-only counters for one durable queue."""
    c = contract(queue)
    stamp = _now(now)
    out: dict[str, Any] = {
        "queue": queue, "table": c.table, "by_status": {},
        "queued": 0, "claimed": 0, "expired_leases": 0,
        "oldest_wait_seconds": 0.0,
    }
    try:
        rows = conn.execute(
            f"SELECT status, COUNT(*) AS n FROM {c.table} GROUP BY status"
        ).fetchall()
    except sqlite3.OperationalError:
        return out
    for row in rows:
        out["by_status"][str(row["status"])] = int(row["n"] or 0)
    out["queued"] = int(out["by_status"].get(c.queued_status, 0))
    out["claimed"] = int(out["by_status"].get(c.claimed_status, 0))
    try:
        out["expired_leases"] = int(conn.execute(
            f"SELECT COUNT(*) FROM {c.table} WHERE status=? AND "
            f"lease_expires_at IS NOT NULL AND julianday(lease_expires_at) <= julianday(?)",
            (c.claimed_status, stamp)).fetchone()[0] or 0)
    except sqlite3.OperationalError:
        out["expired_leases"] = 0
    wait_col = "enqueued_at" if c.name == QUEUE_DELIVERY else "created_at"
    try:
        oldest = conn.execute(
            f"SELECT {wait_col} FROM {c.table} WHERE status=? "
            f"AND {wait_col} IS NOT NULL ORDER BY {wait_col} LIMIT 1",
            (c.queued_status,)).fetchone()
    except sqlite3.OperationalError:
        oldest = None
    if oldest is not None:
        out["oldest_wait_seconds"] = round(
            _parse_seconds_between(oldest[0], stamp), 2)
    return out


def stats_all(conn: sqlite3.Connection, *, now: str | None = None) -> dict:
    stamp = _now(now)
    return {name: queue_stats(conn, name, now=stamp) for name in QUEUE_NAMES}
