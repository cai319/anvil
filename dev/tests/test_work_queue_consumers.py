"""#487: durable work queue contract across background jobs, delivery & wake."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config, perf_metrics
from anvil.db import connect, open_conn
from anvil.services import background_jobs
from anvil.services import run_delivery
from anvil.services import work_queue
from anvil.util import now_iso


def _enqueue_wake(conn, *, note="hello", key=None):
    from anvil.services import wake as wake_service

    stamp = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (stamp, stamp))
    conn.execute(
        "INSERT OR IGNORE INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES "
        "('dev','Dev','/tmp/dev','{}',?,?,1)", (stamp, stamp))
    conn.commit()
    req_id = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", reason="mention",
        note=note, idempotency_key=key)
    conn.commit()
    return req_id


def _bg_manager(tmp_path, **kwargs):
    db_path = str(tmp_path / "jobs.db")
    conn = connect(db_path)
    background_jobs.ensure_schema(conn)
    conn.close()
    return background_jobs.BackgroundJobManager(db_path, **kwargs)


def test_background_manager_recovers_queued_and_expired_claimed_jobs_once(tmp_path):
    db_path = str(tmp_path / "jobs.db")
    conn = connect(db_path)
    background_jobs.ensure_schema(conn)
    stamp = now_iso()
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    conn.execute(
        "INSERT INTO background_jobs (id, kind, status, payload_json, "
        "attempts, max_attempts, next_available_at, created_at, updated_at) "
        "VALUES ('job-q','echo','queued','{\"value\": 1}',0,1,?,?,?)",
        (stamp, stamp, stamp))
    conn.execute(
        "INSERT INTO background_jobs (id, kind, status, payload_json, "
        "attempts, max_attempts, claim_token, fence, heartbeat_at, "
        "lease_expires_at, next_available_at, created_at, updated_at) "
        "VALUES ('job-r','echo','running','{\"value\": 2}',1,1,"
        "'old-token',1,?,?,?,?,?)",
        (past, past, stamp, stamp, stamp))
    conn.commit()
    conn.close()

    calls: list[int] = []
    lock = threading.Lock()

    def handler(ctx, payload):
        with lock:
            calls.append(int(payload["value"]))
        return {"value": payload["value"]}

    manager = background_jobs.BackgroundJobManager(db_path, max_workers=2)
    try:
        manager.register("echo", handler)
        for job_id in ("job-q", "job-r"):
            done = manager.wait(job_id, timeout=5)
            assert done["status"] == "succeeded", done
        assert sorted(calls) == [1, 2]
        assert len(calls) == 2
        conn = open_conn(db_path)
        try:
            row = conn.execute(
                "SELECT status, attempts, claim_token, fence "
                "FROM background_jobs WHERE id='job-r'").fetchone()
            assert row["status"] == "succeeded"
            assert row["claim_token"] is None
            assert row["fence"] >= 2
        finally:
            conn.close()
        manager.reconcile()
        time.sleep(0.1)
        assert sorted(calls) == [1, 2]
    finally:
        manager.shutdown()


def test_background_manager_heartbeat_keeps_claim_alive(tmp_path):
    manager = _bg_manager(tmp_path, max_workers=1, lease_seconds=0.25)
    entered = threading.Event()
    release = threading.Event()
    try:
        def handler(ctx, payload):
            entered.set()
            release.wait(5)
            return {"ok": True}

        manager.register("slow-heartbeat", handler)
        job = manager.submit("slow-heartbeat", {})
        assert entered.wait(2)
        conn = open_conn(manager.db_path)
        try:
            initial = dict(conn.execute(
                "SELECT heartbeat_at, lease_expires_at, fence, claim_token "
                "FROM background_jobs WHERE id=?",
                (job["id"],)).fetchone())
            time.sleep(0.4)
            later = dict(conn.execute(
                "SELECT heartbeat_at, lease_expires_at, fence, claim_token "
                "FROM background_jobs WHERE id=?",
                (job["id"],)).fetchone())
            assert later["heartbeat_at"] > initial["heartbeat_at"]
            assert later["lease_expires_at"] > initial["lease_expires_at"]
            assert later["fence"] == initial["fence"]
            # Another worker cannot steal an actively heartbeated lease.
            assert work_queue.claim_item(
                conn, work_queue.QUEUE_BACKGROUND, job["id"],
                worker_id="intruder", lease_seconds=1) is None
        finally:
            conn.close()
        release.set()
        done = manager.wait(job["id"], timeout=5)
        assert done["status"] == "succeeded"
    finally:
        release.set()
        manager.shutdown()


def test_background_job_cancel_fences_late_handler_completion(tmp_path):
    manager = _bg_manager(tmp_path, max_workers=1)
    entered = threading.Event()
    release = threading.Event()
    try:
        def handler(ctx, payload):
            entered.set()
            release.wait(5)
            return {"late": True}

        manager.register("late", handler)
        job = manager.submit("late", {})
        assert entered.wait(2)
        canceled = manager.cancel(job["id"])
        assert canceled["status"] == "canceled"
        release.set()
        time.sleep(0.2)
        after = manager.get(job["id"])
        assert after["status"] == "canceled"
        assert after["result"] is None
        conn = open_conn(manager.db_path)
        try:
            row = conn.execute(
                "SELECT fence, claim_token FROM background_jobs WHERE id=?",
                (job["id"],)).fetchone()
            assert row["claim_token"] is None
            assert int(row["fence"]) >= 2
        finally:
            conn.close()
    finally:
        release.set()
        manager.shutdown()


def test_background_job_concurrent_duplicate_submit_runs_once(tmp_path):
    manager = _bg_manager(tmp_path, max_workers=4)
    calls = {"n": 0}
    lock = threading.Lock()
    try:
        def handler(ctx, payload):
            time.sleep(0.05)
            with lock:
                calls["n"] += 1
            return {"ok": True}

        manager.register("once", handler)
        barrier = threading.Barrier(6)
        ids: list[str] = []
        errors: list[BaseException] = []

        def submit():
            try:
                barrier.wait(2)
                job = manager.submit("once", {}, idempotency_key="dup-key")
                with lock:
                    ids.append(job["id"])
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=submit) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        assert not errors
        assert len(set(ids)) == 1
        done = manager.wait(ids[0], timeout=5)
        assert done["status"] == "succeeded"
        assert calls["n"] == 1
        conn = open_conn(manager.db_path)
        try:
            assert conn.execute(
                "SELECT COUNT(*) FROM background_jobs WHERE idempotency_key=?",
                ("dup-key",)).fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        manager.shutdown()


def test_background_job_queue_overflow_rejects_bounded_without_losing_work(
        tmp_path):
    manager = _bg_manager(tmp_path, max_workers=1, max_pending=1)
    entered = threading.Event()
    release = threading.Event()
    try:
        manager.register("block", lambda ctx, payload: (
            entered.set(), release.wait(5), {"ok": True})[2])
        first = manager.submit("block", {}, idempotency_key="b1")
        assert entered.wait(2)
        with pytest.raises(background_jobs.JobQueueFullError):
            manager.submit("block", {})
        # Idempotent replay of the existing job still returns it while full.
        same = manager.submit("block", {}, idempotency_key="b1")
        assert same["id"] == first["id"]
        assert same["reused"] is True
        release.set()
        assert manager.wait(first["id"], timeout=5)["status"] == "succeeded"
        second = manager.submit("block", {})
        assert manager.wait(second["id"], timeout=5)["status"] == "succeeded"
        conn = open_conn(manager.db_path)
        try:
            rows = conn.execute(
                "SELECT status FROM background_jobs ORDER BY created_at").fetchall()
            assert [r["status"] for r in rows] == ["succeeded", "succeeded"]
        finally:
            conn.close()
    finally:
        release.set()
        manager.shutdown()


# ---------------------------------------------------------------------------
# Persisted run delivery queue
# ---------------------------------------------------------------------------


def _delivery_env(tmp_path, monkeypatch):
    from anvil.services import runs as runs_service

    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    conn = connect(str(tmp_path / "delivery.db"))
    stamp = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (stamp, stamp))
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "enabled,created_at,updated_at) VALUES "
        "('dev','Dev',?,'{}',1,?,?)", (str(data / "agents" / "dev"), stamp, stamp))
    conn.commit()
    run = runs_service.create_run(conn, "dev", "T1", prompt="work")
    return conn, run


def test_run_delivery_claim_fence_heartbeat_and_idempotency(tmp_path, monkeypatch):
    conn, run = _delivery_env(tmp_path, monkeypatch)
    try:
        first = run_delivery.enqueue(
            conn, run["id"], priority=20, idempotency_key="deliver-once",
            now="2026-01-01T00:00:00+00:00")
        again = run_delivery.enqueue(
            conn, run["id"], priority=10, idempotency_key="deliver-once",
            now="2026-01-01T00:00:01+00:00")
        assert again["id"] == first["id"]
        assert again["priority"] == 20
        assert first["fence"] == 0

        claim = run_delivery.claim_delivery(
            conn, run["id"], worker_id="w1", lease_seconds=5,
            now="2026-01-01T00:00:01+00:00")
        assert claim is not None
        assert claim.fence == 1 and claim.attempt == 1
        assert claim.claim_token
        assert run_delivery.claim_delivery(
            conn, run["id"], worker_id="w2", lease_seconds=5,
            now="2026-01-01T00:00:02+00:00") is None

        beat = run_delivery.heartbeat_delivery(
            conn, claim, lease_seconds=10, now="2026-01-01T00:00:04+00:00")
        assert beat.fence == claim.fence
        assert beat.lease_expires_at > claim.lease_expires_at

        # Lease expiry + reclaim bumps fence; old token cannot complete/drop.
        reclaimed = run_delivery.claim_delivery(
            conn, run["id"], worker_id="w2", lease_seconds=5,
            now="2026-01-01T00:00:20+00:00")
        assert reclaimed is not None
        assert reclaimed.fence == 2
        assert reclaimed.attempt == 2
        assert run_delivery.mark_delivered(
            conn, run["id"], claim_token=claim.claim_token,
            fence=claim.fence, now="2026-01-01T00:00:21+00:00") is False
        assert run_delivery.is_queued(conn, run["id"])

        # New owner can still fail-release into backoff or complete.
        released = run_delivery.release(
            conn, run["id"], retry_at="2026-01-01T00:00:30+00:00",
            reason="spawn_error", claim=reclaimed,
            now="2026-01-01T00:00:22+00:00")
        assert released is True
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "queued"
        assert row["next_delivery_at"] == "2026-01-01T00:00:30+00:00"
        assert row["dropped_reason"] == "spawn_error"

        third = run_delivery.claim_delivery(
            conn, run["id"], worker_id="w3", lease_seconds=5,
            now="2026-01-01T00:00:31+00:00")
        assert third is not None and third.fence == 3
        assert run_delivery.mark_delivered(
            conn, run["id"], claim=third,
            now="2026-01-01T00:00:32+00:00") is True
        done = run_delivery.get(conn, run["id"])
        assert done["status"] == "delivered"
        assert done["claim_token"] is None
        assert done["delivered_at"] == "2026-01-01T00:00:32+00:00"

        # A replay with the same explicit idempotency key does not create a
        # second delivery row.
        replay = run_delivery.enqueue(
            conn, run["id"], priority=20, idempotency_key="deliver-once")
        assert replay["id"] == done["id"]
        assert replay["status"] == "delivered"
    finally:
        conn.close()


def test_run_delivery_reconcile_reclaims_expired_claim_only(tmp_path, monkeypatch):
    conn, run = _delivery_env(tmp_path, monkeypatch)
    try:
        run_delivery.enqueue(conn, run["id"], priority=20,
                             now="2026-01-01T00:00:00+00:00")
        claim = run_delivery.claim_delivery(
            conn, run["id"], worker_id="w1", lease_seconds=5,
            now="2026-01-01T00:00:01+00:00")
        assert claim is not None
        # Active lease is untouched by reconcile.
        report = run_delivery.reconcile_expired(
            conn, now="2026-01-01T00:00:02+00:00")
        assert report["requeued"] == 0
        assert run_delivery.get(conn, run["id"])["status"] == "delivering"
        # Expired lease is reclaimed back to queued with fence retained.
        report = run_delivery.reconcile_expired(
            conn, now="2026-01-01T00:00:10+00:00")
        assert report["requeued"] == 1
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "queued"
        assert row["claim_token"] is None
        assert row["fence"] == 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Wake requests
# ---------------------------------------------------------------------------


def test_wake_enqueue_idempotency_key_and_claim_fence(tmp_path):
    from anvil.services import wake as wake_service

    conn = connect(str(tmp_path / "wake.db"))
    try:
        req_id = _enqueue_wake(conn, key="wake-key-1", note="first")
        replay = wake_service.enqueue(
            conn, task_id="T1", role_slug="dev", reason="mention",
            note="second", idempotency_key="wake-key-1")
        assert replay == req_id
        rows = conn.execute(
            "SELECT note FROM wake_requests WHERE id=?", (req_id,)).fetchall()
        assert len(rows) == 1 and rows[0]["note"] == "first"

        from datetime import datetime, timedelta, timezone
        base = datetime.now(timezone.utc)

        def at(seconds: float) -> str:
            return (base + timedelta(seconds=seconds)).isoformat()

        claim = wake_service.claim(
            conn, req_id, worker_id="sched", lease_seconds=5, now=at(1))
        assert claim is not None
        assert claim.fence == 1 and claim.attempt == 1
        assert wake_service.claim(
            conn, req_id, worker_id="sched2", lease_seconds=5, now=at(2)) is None
        beat = wake_service.heartbeat(
            conn, claim, lease_seconds=10, now=at(3))
        assert beat.fence == claim.fence

        # Crash/reclaim after lease expiry: requeued, attempts bumped.
        report = wake_service.reconcile_expired(conn, now=at(20))
        assert report["requeued"] == 1
        row = conn.execute(
            "SELECT status, claim_token, fence, attempts FROM wake_requests "
            "WHERE id=?", (req_id,)).fetchone()
        assert row["status"] == "pending"
        assert row["claim_token"] is None
        assert row["fence"] == 1
        assert row["attempts"] == 2

        second = wake_service.claim(
            conn, req_id, worker_id="sched2", lease_seconds=5, now=at(21))
        assert second is not None and second.fence == 2

        # The stale owner's completion/mark is fenced and cannot overwrite.
        assert wake_service.mark(
            conn, req_id, "done", "stale", claim=claim, now=at(22)) is False
        assert conn.execute(
            "SELECT status FROM wake_requests WHERE id=?",
            (req_id,)).fetchone()["status"] == "processing"
        assert wake_service.mark(
            conn, req_id, "done", "ok", claim=second, now=at(23)) is True
        done = conn.execute(
            "SELECT status, detail, claim_token, fence FROM wake_requests "
            "WHERE id=?", (req_id,)).fetchone()
        assert done["status"] == "done"
        assert done["detail"] == "ok"
        assert done["claim_token"] is None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Scheduler periodic reconcile
# ---------------------------------------------------------------------------


def test_scheduler_periodic_reconcile_reclaims_all_queues_and_resumes_job(
        tmp_path, monkeypatch):
    from anvil.scheduler import Scheduler
    from tests.graph.conftest import make_env

    env = make_env(tmp_path, monkeypatch)
    manager = background_jobs.BackgroundJobManager(env["db_path"], max_workers=1)
    calls: list[str] = []
    lock = threading.Lock()

    def probe(ctx, payload):
        with lock:
            calls.append(str(payload.get("v")))
        return {"ok": True}

    manager.register("probe", probe)
    conn = open_conn(env["db_path"])
    try:
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        stamp = now_iso()
        conn.execute(
            "INSERT INTO run_deliveries (run_id, role_slug, task_id, status, "
            "enqueued_at, attempts, next_delivery_at, next_available_at, "
            "claimed_at, claim_token, fence, heartbeat_at, lease_expires_at, "
            "updated_at) VALUES ('R-EXP','dev','T-X','delivering',?,1,?,?,?,"
            "'old-delivery',1,?,?,?)",
            (past, past, past, past, past, past, stamp))
        conn.execute(
            "INSERT INTO wake_requests (task_id, role_slug, reason, note, "
            "status, attempts, claimed_at, claim_token, fence, heartbeat_at, "
            "lease_expires_at, next_available_at, created_at, updated_at) "
            "VALUES ('T-MISSING','dev','mention','hi','processing',1,?,"
            "'old-wake',1,?,?,?,?,?)",
            (past, past, past, past, past, past))
        conn.execute(
            "INSERT INTO background_jobs (id, kind, status, payload_json, "
            "attempts, max_attempts, claim_token, fence, heartbeat_at, "
            "lease_expires_at, next_available_at, created_at, updated_at) "
            "VALUES ('job-exp','probe','running','{\"v\":\"once\"}',1,3,"
            "'old-job',1,?,?,?,?,?)",
            (past, past, past, stamp, stamp))
        conn.commit()
    finally:
        conn.close()

    def _flush_wake(db_path: str) -> None:
        conn = open_conn(db_path)
        try:
            sched._flush_wake_requests(conn)
        finally:
            conn.close()

    sched = Scheduler(env["db_path"], env["orch"], background_jobs=manager)
    try:
        _flush_wake(env["db_path"])
        done = manager.wait("job-exp", timeout=5)
        assert done["status"] == "succeeded", done
        assert calls == ["once"]

        conn = open_conn(env["db_path"])
        try:
            delivery = conn.execute(
                "SELECT status, claim_token, fence FROM run_deliveries "
                "WHERE run_id='R-EXP'").fetchone()
            assert delivery["status"] == "queued"
            assert delivery["claim_token"] is None
            assert delivery["fence"] == 1
            wake = conn.execute(
                "SELECT status, claim_token, fence, attempts FROM wake_requests "
                "WHERE role_slug='dev'").fetchone()
            assert wake["status"] != "processing"
            assert wake["claim_token"] is None
            assert wake["fence"] >= 2
            assert wake["attempts"] >= 2
            job = conn.execute(
                "SELECT status, claim_token, fence FROM background_jobs "
                "WHERE id='job-exp'").fetchone()
            assert job["status"] == "succeeded"
            assert job["claim_token"] is None
            assert job["fence"] >= 2
        finally:
            conn.close()

        # A second tick is idempotent: no duplicate handler execution.
        _flush_wake(env["db_path"])
        time.sleep(0.1)
        assert calls == ["once"]
    finally:
        manager.shutdown()
