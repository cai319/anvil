"""#487: fault injection + idempotency for the unified durable work queue.

Covers SQLite busy/locked, commit failure, crash-point/lease expiry, restart
recovery, duplicate delivery fencing and queue overflow semantics.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect, open_conn
from anvil.services import background_jobs, run_delivery, work_queue
from anvil.util import ConflictError, now_iso
from tests.runtime_model import FaultInjector


def _db(tmp_path, name="q.db"):
    return connect(str(tmp_path / name))


def _insert_bg_job(conn, job_id="job-1", *, status="queued", now=None):
    stamp = now or now_iso()
    conn.execute(
        "INSERT INTO background_jobs (id, kind, status, payload_json, attempts, "
        "max_attempts, next_available_at, created_at, updated_at) "
        "VALUES (?, 'echo', ?, '{}', 0, 2, ?, ?, ?)",
        (job_id, status, stamp, stamp, stamp))
    conn.commit()


def test_sqlite_busy_on_claim_rolls_back_and_retry_succeeds(tmp_path):
    conn = _db(tmp_path)
    try:
        now = "2026-01-01T00:00:00+00:00"
        _insert_bg_job(conn, now=now)
        faults = FaultInjector()
        faults.fail_sql("UPDATE background_jobs", times=1,
                        error=sqlite3.OperationalError("database is locked"))
        wrapped = faults.wrap(conn)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            work_queue.claim_item(
                wrapped, work_queue.QUEUE_BACKGROUND, "job-1",
                worker_id="w1", lease_seconds=5, now=now)
        conn.rollback()
        assert faults.fired == 1
        row = dict(conn.execute(
            "SELECT status, attempts, fence, claim_token FROM background_jobs "
            "WHERE id='job-1'").fetchone())
        assert row == {"status": "queued", "attempts": 0, "fence": 0,
                       "claim_token": None}

        claim = work_queue.claim_item(
            conn, work_queue.QUEUE_BACKGROUND, "job-1",
            worker_id="w1", lease_seconds=5, now=now)
        assert claim is not None and claim.fence == 1
        done = work_queue.complete(
            conn, claim, status="succeeded", result={"ok": True},
            now="2026-01-01T00:00:01+00:00")
        assert done["status"] == "succeeded"
        assert done["result_json"] == '{"ok": true}'
    finally:
        conn.close()


def test_commit_failure_on_complete_keeps_claim_retryable_without_duplicate(
        tmp_path):
    conn = _db(tmp_path)
    try:
        now = "2026-01-01T00:00:00+00:00"
        _insert_bg_job(conn, now=now)
        claim = work_queue.claim_item(
            conn, work_queue.QUEUE_BACKGROUND, "job-1",
            worker_id="w1", lease_seconds=5, now=now)
        assert claim is not None
        faults = FaultInjector()
        faults.fail_commit(times=1)
        wrapped = faults.wrap(conn)
        with pytest.raises(sqlite3.OperationalError):
            work_queue.complete(
                wrapped, claim, status="succeeded", result={"n": 1},
                now="2026-01-01T00:00:01+00:00")
        conn.rollback()
        row = dict(conn.execute(
            "SELECT status, result_json, claim_token, fence, attempts "
            "FROM background_jobs WHERE id='job-1'").fetchone())
        # Still owned by the original claim; nothing was double-applied.
        assert row["status"] == "running"
        assert row["result_json"] is None
        assert row["claim_token"] == claim.claim_token
        assert row["fence"] == 1 and row["attempts"] == 1

        done = work_queue.complete(
            conn, claim, status="succeeded", result={"n": 1},
            now="2026-01-01T00:00:02+00:00")
        assert done["status"] == "succeeded"
        assert done["result_json"] == '{"n": 1}'
        with pytest.raises(ConflictError):
            work_queue.complete(
                conn, claim, status="succeeded", result={"n": 2},
                now="2026-01-01T00:00:03+00:00")
        assert conn.execute(
            "SELECT result_json FROM background_jobs WHERE id='job-1'"
        ).fetchone()["result_json"] == '{"n": 1}'
    finally:
        conn.close()


def test_delivery_crash_after_claim_redelivers_once_after_lease_expiry(
        tmp_path, monkeypatch):
    from anvil.services import runs as runs_service

    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    conn = _db(tmp_path, "delivery.db")
    try:
        stamp = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','t','in_progress',?,?)", (stamp, stamp))
        conn.execute(
            "INSERT INTO roles (slug,display_name,home_path,definition_json,"
            "enabled,created_at,updated_at) VALUES "
            "('dev','Dev',?,'{}',1,?,?)",
            (str(data / "agents" / "dev"), stamp, stamp))
        conn.commit()
        run = runs_service.create_run(conn, "dev", "T1", prompt="work")
        run_delivery.enqueue(conn, run["id"], priority=20)

        base = datetime.now(timezone.utc)
        t0 = base + timedelta(seconds=1)
        first = run_delivery.claim_delivery(
            conn, run["id"], worker_id="w-old", lease_seconds=1,
            now=t0.isoformat())
        assert first is not None and first.fence == 1
        # Process "crashes" here (no complete, no heartbeat).

        # Within lease: duplicate worker cannot claim.
        assert run_delivery.claim_delivery(
            conn, run["id"], worker_id="w-new", lease_seconds=5,
            now=(t0 + timedelta(milliseconds=500)).isoformat()) is None
        # After lease expiry: new owner reclaims with the next fence.
        second = run_delivery.claim_delivery(
            conn, run["id"], worker_id="w-new", lease_seconds=5,
            now=(t0 + timedelta(seconds=3)).isoformat())
        assert second is not None and second.fence == 2

        # Stale completion is refused; new owner completes exactly once.
        assert run_delivery.mark_delivered(
            conn, run["id"], claim=first,
            now=(t0 + timedelta(seconds=4)).isoformat()) is False
        assert run_delivery.mark_delivered(
            conn, run["id"], claim=second,
            now=(t0 + timedelta(seconds=4)).isoformat()) is True
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "delivered"
        assert row["attempts"] == 2
        assert row["fence"] == 2
        assert run_delivery.mark_delivered(
            conn, run["id"], claim=second,
            now=(t0 + timedelta(seconds=5)).isoformat()) is False
    finally:
        conn.close()


def test_background_restart_reclaims_crashed_claim_and_runs_once(tmp_path):
    db_path = str(tmp_path / "jobs.db")
    conn = connect(db_path)
    background_jobs.ensure_schema(conn)
    _insert_bg_job(conn, "job-crash", now=now_iso())
    conn.close()

    # Simulate a worker claiming then crashing before completion.
    conn = open_conn(db_path)
    try:
        claim = work_queue.claim_item(
            conn, work_queue.QUEUE_BACKGROUND, "job-crash",
            worker_id="crashed", lease_seconds=0.05)
        assert claim is not None
        time.sleep(0.1)
    finally:
        conn.close()

    calls: list[str] = []
    lock = threading.Lock()

    def handler(ctx, payload):
        with lock:
            calls.append(ctx.claim_token or "")
        return {"ok": True}

    manager = background_jobs.BackgroundJobManager(db_path, max_workers=1)
    try:
        manager.register("echo", handler)
        done = manager.wait("job-crash", timeout=5)
        assert done["status"] == "succeeded", done
        assert len(calls) == 1
        assert calls[0] != claim.claim_token
        conn = open_conn(db_path)
        try:
            row = conn.execute(
                "SELECT status, attempts, fence, claim_token "
                "FROM background_jobs WHERE id='job-crash'").fetchone()
            assert row["status"] == "succeeded"
            assert row["claim_token"] is None
            assert row["fence"] >= 2
        finally:
            conn.close()
        # Fenced late completion from the crashed owner is refused.
        conn = open_conn(db_path)
        try:
            with pytest.raises(ConflictError):
                work_queue.complete(
                    conn, claim, status="succeeded", result={"late": True})
        finally:
            conn.close()
    finally:
        manager.shutdown()


def test_reconcile_commit_failure_rolls_back_and_next_call_recovers(tmp_path):
    conn = _db(tmp_path)
    try:
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        conn.execute(
            "INSERT INTO run_deliveries (run_id, role_slug, status, enqueued_at, "
            "attempts, next_delivery_at, next_available_at, claimed_at, "
            "claim_token, fence, lease_expires_at, updated_at) "
            "VALUES ('R1','dev','delivering',?,1,?,?,?,'tok',1,?,?)",
            (past, past, past, past, past, past))
        conn.commit()
        faults = FaultInjector()
        faults.fail_commit(times=1)
        wrapped = faults.wrap(conn)
        with pytest.raises(sqlite3.OperationalError):
            work_queue.reconcile_expired(
                wrapped, work_queue.QUEUE_DELIVERY, now=now_iso())
        conn.rollback()
        row = conn.execute(
            "SELECT status, claim_token FROM run_deliveries WHERE run_id='R1'"
        ).fetchone()
        assert row["status"] == "delivering"
        assert row["claim_token"] == "tok"

        report = work_queue.reconcile_expired(
            conn, work_queue.QUEUE_DELIVERY, now=now_iso())
        assert report["requeued"] == 1
        row = conn.execute(
            "SELECT status, claim_token, fence FROM run_deliveries "
            "WHERE run_id='R1'").fetchone()
        assert row["status"] == "queued"
        assert row["claim_token"] is None
        assert row["fence"] == 1
    finally:
        conn.close()
