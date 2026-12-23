"""跨进程唤醒请求：服务层登记，scheduler 统一解析目标 run/step 后投递。

为什么单独一条队列：
- delegation 的 submit/accept/reject/cancel 发生在服务层（API/CLI/工作流内部），
  这里拿不到 orchestrator，也不能直接 spawn；
- 父 step 可能处于 suspended、尚无 run、或已被重置为 pending 三种形态，
  目标解析必须放在掌握 starter/泵能力的 scheduler 里做；
- 唤醒必须可持久化：服务重启后仍要补投，不能只靠一次内存调用。
"""
from __future__ import annotations

import sqlite3

from .. import diagnostics, request_context
from ..util import now_iso
from . import work_queue


def enqueue(conn: sqlite3.Connection, *, task_id: str, role_slug: str,
            reason: str, note: str, workflow_id: str | None = None,
            step_id: str | None = None, slice_key: str | None = None,
            idempotency_key: str | None = None) -> int | None:
    """登记一条唤醒请求；同一 (task, role, workflow, step, reason) 未处理时去重。"""
    if not task_id or not role_slug or not reason or not str(note or "").strip():
        return None
    note = str(note).strip()
    trace_id = request_context.get_request_id()
    stamp = now_iso()
    key = str(idempotency_key).strip() if idempotency_key else None
    if key:
        existing_key = conn.execute(
            "SELECT id FROM wake_requests WHERE idempotency_key=? "
            "ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        if existing_key is not None:
            return int(existing_key["id"])
    existing = conn.execute(
        "SELECT id, status FROM wake_requests WHERE status='pending' AND task_id=? "
        "AND role_slug=? AND COALESCE(workflow_id,'')=? AND COALESCE(step_id,'')=? "
        "AND reason=? ORDER BY id DESC LIMIT 1",
        (task_id, role_slug, workflow_id or "", step_id or "", reason)).fetchone()
    if existing is not None:
        # 同一 pending 请求：用最新 note 覆盖（例如两次 reject 的不同 feedback）。
        conn.execute(
            "UPDATE wake_requests SET note=?, request_id=COALESCE(?, request_id), "
            "idempotency_key=COALESCE(idempotency_key, ?), updated_at=? "
            "WHERE id=?",
            (note, trace_id, key, stamp, existing["id"]))
        return int(existing["id"])
    from .. import config
    max_attempts = max(1, int(getattr(
        config, "WAKE_REQUEST_MAX_ATTEMPTS", 24) or 24))
    try:
        cur = conn.execute(
            "INSERT INTO wake_requests (task_id, role_slug, workflow_id, step_id, "
            "slice_key, reason, note, status, attempts, idempotency_key, "
            "max_attempts, next_available_at, fence, created_at, updated_at, "
            "request_id) "
            "VALUES (?,?,?,?,?,?,?,'pending',0,?,?,?,0,?,?,?)",
            (task_id, role_slug, workflow_id, step_id, slice_key, reason,
             note, key, max_attempts, stamp, stamp, stamp, trace_id))
    except sqlite3.IntegrityError:
        if key:
            row = conn.execute(
                "SELECT id FROM wake_requests WHERE idempotency_key=? "
                "ORDER BY id DESC LIMIT 1", (key,)).fetchone()
            if row is not None:
                return int(row["id"])
        # 并发 enqueue：复用刚插入的 pending 行并更新 note。
        row = conn.execute(
            "SELECT id FROM wake_requests WHERE status='pending' AND task_id=? "
            "AND role_slug=? AND COALESCE(workflow_id,'')=? "
            "AND COALESCE(step_id,'')=? AND reason=? ORDER BY id DESC LIMIT 1",
            (task_id, role_slug, workflow_id or "", step_id or "", reason)).fetchone()
        if row is None:
            raise
        conn.execute(
            "UPDATE wake_requests SET note=?, request_id=COALESCE(?, request_id), "
            "updated_at=? WHERE id=?", (note, trace_id, stamp, row["id"]))
        return int(row["id"])
    diagnostics.record("DEBUG", "scheduler", "wake_queued", task_id=task_id,
                       role=role_slug, step=step_id)
    return int(cur.lastrowid)


def pending(conn: sqlite3.Connection, limit: int = 50,
            now: str | None = None) -> list[dict]:
    stamp = now or now_iso()
    return [dict(r) for r in conn.execute(
        "SELECT * FROM wake_requests WHERE status='pending' "
        "AND (next_available_at IS NULL "
        "     OR julianday(next_available_at) <= julianday(?)) "
        "ORDER BY id LIMIT ?",
        (stamp, max(1, int(limit)))).fetchall()]


def claim(conn: sqlite3.Connection, req_id: int, *,
          worker_id: str = "scheduler",
          lease_seconds: float | None = None,
          now: str | None = None,
          commit: bool = True) -> work_queue.Claim | None:
    """Claim one pending wake request (unified token/fence/lease contract)."""
    return work_queue.claim_item(
        conn, work_queue.QUEUE_WAKE, int(req_id), worker_id=worker_id,
        lease_seconds=lease_seconds, now=now, commit=commit)


def heartbeat(conn: sqlite3.Connection, claim_or_id, *,
              claim_token: str | None = None, fence: int | None = None,
              lease_seconds: float | None = None, now: str | None = None,
              commit: bool = True) -> work_queue.Claim:
    if isinstance(claim_or_id, work_queue.Claim):
        return work_queue.heartbeat(
            conn, claim_or_id, lease_seconds=lease_seconds, now=now,
            commit=commit)
    return work_queue.heartbeat(
        conn, work_queue.QUEUE_WAKE, int(claim_or_id),
        claim_token=claim_token, fence=fence, lease_seconds=lease_seconds,
        now=now, commit=commit)


def mark(conn: sqlite3.Connection, req_id: int, status: str,
         detail: str | None = None, *,
         claim: work_queue.Claim | None = None,
         claim_token: str | None = None, fence: int | None = None,
         now: str | None = None,
         commit: bool = True) -> bool:
    """processing/done/skipped/failed；detail 保留最后一次解析结果，便于排查.

    With a claim, completion is CAS-fenced on token+fence+lease and stale
    owners cannot overwrite a reclaimed request.
    """
    stamp = now or now_iso()
    detail_text = (detail or "")[:500] or None
    if claim is not None or claim_token is not None:
        try:
            work_queue.complete(
                conn, work_queue.QUEUE_WAKE, int(req_id), claim=claim,
                claim_token=claim_token, fence=fence, status=status,
                values={"detail": detail_text, "claimed_at": stamp},
                now=stamp, commit=commit)
        except work_queue.ClaimLostError:
            return False
        return True
    conn.execute(
        "UPDATE wake_requests SET status=?, claimed_at=?, detail=?, "
        "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
        "fence=COALESCE(fence,0)+1, updated_at=? WHERE id=?",
        (status, stamp, detail_text, stamp, req_id))
    if commit:
        conn.commit()
    return True


def fail(conn: sqlite3.Connection, req_id: int, detail: str, *,
         claim: work_queue.Claim | None = None,
         claim_token: str | None = None, fence: int | None = None,
         now: str | None = None, commit: bool = True) -> bool:
    return mark(
        conn, req_id, "failed", detail, claim=claim,
        claim_token=claim_token, fence=fence, now=now, commit=commit)


def requeue(conn: sqlite3.Connection, req_id: int,
            detail: str | None = None, *,
            claim: work_queue.Claim | None = None,
            claim_token: str | None = None, fence: int | None = None,
            next_available_at: str | None = None,
            now: str | None = None,
            commit: bool = True) -> bool:
    """投递未成功（目标仍在 running / pump 失败）：保留 pending 重试。

    A claimed request is released through the shared contract without spending
    another attempt (claim already counted it); legacy unclaimed callers keep
    the old increment behaviour. Unique pending conflicts supersede the older
    request instead of failing delivery of newer work.
    """
    stamp = now or now_iso()
    detail_text = (detail or "")[:500] or None
    has_claim = claim is not None or claim_token is not None
    try:
        if has_claim:
            work_queue.requeue(
                conn, work_queue.QUEUE_WAKE, int(req_id), claim=claim,
                claim_token=claim_token, fence=fence, reason=detail_text,
                next_available_at=next_available_at or stamp,
                now=stamp, commit=False)
            if commit:
                conn.commit()
            return True
        conn.execute(
            "UPDATE wake_requests SET status='pending', claimed_at=NULL, "
            "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
            "fence=COALESCE(fence,0)+1, "
            "attempts=COALESCE(attempts,0)+1, detail=COALESCE(?, detail), "
            "next_available_at=?, updated_at=? WHERE id=?",
            (detail_text, next_available_at or stamp, stamp, int(req_id)))
        if commit:
            conn.commit()
        return True
    except work_queue.ClaimLostError:
        return False
    except sqlite3.IntegrityError:
        # 同目标已有更新的 pending 请求：本请求被 supersede，避免唯一索引冲突。
        if has_claim:
            try:
                work_queue.complete(
                    conn, work_queue.QUEUE_WAKE, int(req_id), claim=claim,
                    claim_token=claim_token, fence=fence, status="skipped",
                    values={"detail": "superseded by newer pending request"},
                    now=stamp, commit=commit)
            except work_queue.ClaimLostError:
                return False
            return True
        conn.execute(
            "UPDATE wake_requests SET status='skipped', claimed_at=?, "
            "claim_token=NULL, heartbeat_at=NULL, lease_expires_at=NULL, "
            "fence=COALESCE(fence,0)+1, updated_at=?, "
            "detail='superseded by newer pending request' WHERE id=?",
            (stamp, stamp, int(req_id)))
        if commit:
            conn.commit()
        return True


def reconcile_expired(conn: sqlite3.Connection, *, now: str | None = None,
                      before: str | None = None, force: bool = False,
                      commit: bool = True) -> dict:
    return work_queue.reconcile_expired(
        conn, work_queue.QUEUE_WAKE, now=now, before=before, force=force,
        commit=commit)


def reset_stale(conn: sqlite3.Connection, older_than_iso: str) -> int:
    """调度器崩溃在 processing 中的请求重新排队，保证 at-least-once。"""
    report = reconcile_expired(
        conn, now=now_iso(), before=older_than_iso, commit=True)
    return int(report.get("requeued") or 0) + int(
        report.get("superseded") or 0)


def prune(conn: sqlite3.Connection, older_than_iso: str) -> int:
    """清理已处理的历史请求，避免队列表无限增长。"""
    cur = conn.execute(
        "DELETE FROM wake_requests WHERE status IN ('done','skipped','failed') "
        "AND COALESCE(claimed_at, created_at) < ?", (older_than_iso,))
    return int(cur.rowcount or 0)
