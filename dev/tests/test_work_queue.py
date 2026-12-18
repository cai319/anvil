"""#487: unified durable work queue/worker contract.

All durable background work (background jobs, run deliveries and wake
requests) shares one contract: claim token, monotonic fence, heartbeat/lease
expiry, bounded retry with backoff and idempotency keys. These tests exercise
the contract at the queue service seam and through the three consumers.
"""
from __future__ import annotations

import sqlite3

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import work_queue
from anvil.util import ConflictError, now_iso


def _conn(tmp_path):
    return connect(str(tmp_path / "queue.db"))


def _enqueue_wake(conn, *, note="hello", key=None, now=None):
    from anvil.services import wake as wake_service

    now = now or now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES "
        "('dev','Dev','/tmp/dev','{}',?,?,1)", (now, now))
    conn.commit()
    req_id = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", reason="mention",
        note=note, idempotency_key=key)
    conn.commit()
    return req_id


def test_migration_adds_unified_contract_columns_to_all_queue_tables(tmp_path):
    conn = _conn(tmp_path)
    try:
        for table in ("background_jobs", "run_deliveries", "wake_requests"):
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            assert {
                "idempotency_key", "claim_token", "fence", "heartbeat_at",
                "lease_expires_at", "next_available_at", "attempts",
                "max_attempts", "updated_at",
            } <= cols, table
    finally:
        conn.close()


def test_claim_fence_heartbeat_and_stale_owner_rejection(tmp_path):
    conn = _conn(tmp_path)
    try:
        req_id = _enqueue_wake(conn)
        from datetime import datetime, timedelta, timezone
        base = datetime.now(timezone.utc)

        def at(seconds: float) -> str:
            return (base + timedelta(seconds=seconds)).isoformat()

        first = work_queue.claim_item(
            conn, work_queue.QUEUE_WAKE, req_id, worker_id="worker-a",
            lease_seconds=5, now=at(1))
        assert first is not None
        assert first.fence == 1
        assert first.attempt == 1
        assert first.claim_token

        # A second worker cannot claim an active lease.
        assert work_queue.claim_item(
            conn, work_queue.QUEUE_WAKE, req_id, worker_id="worker-b",
            lease_seconds=5, now=at(2)) is None

        # Heartbeat extends the same claim and fence.
        beat = work_queue.heartbeat(
            conn, first, lease_seconds=10, now=at(4))
        assert beat.fence == first.fence
        assert beat.claim_token == first.claim_token
        assert beat.lease_expires_at > first.lease_expires_at

        # Expire the lease, reclaim with a new fence/token.
        reclaimed = work_queue.claim_item(
            conn, work_queue.QUEUE_WAKE, req_id, worker_id="worker-b",
            lease_seconds=5, now=at(20))
        assert reclaimed is not None
        assert reclaimed.fence == 2
        assert reclaimed.claim_token != first.claim_token
        assert reclaimed.attempt == 2

        # The old owner is fenced: heartbeat and completion fail.
        with pytest.raises(ConflictError):
            work_queue.heartbeat(
                conn, first, lease_seconds=5, now=at(21))
        with pytest.raises(ConflictError):
            work_queue.complete(
                conn, first, status="done", now=at(21))

        done = work_queue.complete(
            conn, reclaimed, status="done", now=at(22))
        assert done["status"] == "done"
        assert done["claim_token"] is None
        # Completion is idempotently refused for the same stale token again.
        with pytest.raises(ConflictError):
            work_queue.complete(
                conn, reclaimed, status="done", now=at(23))
    finally:
        conn.close()


def test_requeue_retry_backoff_and_exhaustion(tmp_path):
    conn = _conn(tmp_path)
    try:
        now = "2026-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO background_jobs (id, kind, status, payload_json, "
            "attempts, max_attempts, next_available_at, created_at, updated_at) "
            "VALUES ('job-1','echo','queued','{}',0,2,?,?,?)",
            (now, now, now))
        conn.commit()

        claim = work_queue.claim_item(
            conn, work_queue.QUEUE_BACKGROUND, "job-1", worker_id="w1",
            lease_seconds=5, now=now)
        assert claim is not None and claim.attempt == 1
        failed = work_queue.fail(
            conn, claim, error="boom", max_attempts=2, retry_base=10,
            retry_cap=10, now="2026-01-01T00:00:01+00:00")
        assert failed["status"] == "queued"
        assert failed["next_available_at"] == "2026-01-01T00:00:11+00:00"
        # Not due before retry_at.
        assert work_queue.claim_item(
            conn, work_queue.QUEUE_BACKGROUND, "job-1", worker_id="w2",
            lease_seconds=5, now="2026-01-01T00:00:05+00:00") is None

        second = work_queue.claim_item(
            conn, work_queue.QUEUE_BACKGROUND, "job-1", worker_id="w2",
            lease_seconds=5, now="2026-01-01T00:00:12+00:00")
        assert second is not None and second.attempt == 2
        exhausted = work_queue.fail(
            conn, second, error="again", max_attempts=2, retry_base=10,
            retry_cap=10, now="2026-01-01T00:00:13+00:00")
        assert exhausted["status"] == "failed"
        assert exhausted["error"] == "again"
        assert exhausted["finished_at"] is not None
    finally:
        conn.close()


def test_concurrent_claims_never_hand_same_item_to_two_workers(tmp_path):
    import threading

    from anvil.db import open_conn

    db_path = str(tmp_path / "concurrent.db")
    conn = connect(db_path)
    stamp = "2026-01-01T00:00:00+00:00"
    try:
        for i in range(12):
            conn.execute(
                "INSERT INTO background_jobs (id, kind, status, payload_json, "
                "attempts, max_attempts, next_available_at, created_at, updated_at) "
                "VALUES (?, 'echo', 'queued', '{}', 0, 1, ?, ?, ?)",
                (f"job-{i}", stamp, stamp, stamp))
        conn.commit()
    finally:
        conn.close()
    claimed: list[str] = []
    lock = threading.Lock()

    def worker(n: int) -> None:
        c = open_conn(db_path)
        try:
            while True:
                claim = work_queue.claim_next(
                    c, work_queue.QUEUE_BACKGROUND, worker_id=f"w{n}",
                    lease_seconds=30, now=stamp)
                if claim is None:
                    break
                with lock:
                    claimed.append(claim.item_id)
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert set(claimed) == {f"job-{i}" for i in range(12)}
    assert len(claimed) == len(set(claimed)) == 12
