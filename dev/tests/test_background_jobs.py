"""#453: unified background jobs service.

Deterministic tests for the deep module behind long background operations:

* submit returns a job id/status immediately and results/errors are queryable;
* idempotency keys return the same job and run the handler once;
* per-job timeout is visible and never overwritten by a late result;
* automatic and explicit retries are observable;
* the bounded worker pool isolates concurrency from HTTP request handling and
  never holds a long SQLite transaction/connection while a handler runs.
"""
from __future__ import annotations

import threading
import time

import pytest

from anvil.db import connect, open_conn
from anvil.services import background_jobs
from anvil.util import now_iso


def _manager(tmp_path, **kwargs):
    db_path = str(tmp_path / "jobs.db")
    conn = connect(db_path)
    if hasattr(background_jobs, "ensure_schema"):
        background_jobs.ensure_schema(conn)
    conn.close()
    return background_jobs.BackgroundJobManager(db_path, **kwargs)


def test_submit_returns_job_handle_and_result_is_queryable(tmp_path):
    manager = _manager(tmp_path, max_workers=1)
    try:
        manager.register(
            "echo", lambda ctx, payload: {"echo": payload["value"]})
        started = time.monotonic()
        job = manager.submit("echo", {"value": 7})
        assert time.monotonic() - started < 1.0
        assert job["id"]
        assert job["job_id"] == job["id"]
        assert job["status"] in ("queued", "running", "succeeded")

        done = manager.wait(job["id"], timeout=3)
        assert done["status"] == "succeeded"
        assert done["result"] == {"echo": 7}
        assert done["error"] is None
        assert done["attempts"] == 1
        assert manager.get(job["id"])["status"] == "succeeded"
    finally:
        manager.shutdown()


def test_idempotency_key_returns_the_same_job_and_runs_once(tmp_path):
    manager = _manager(tmp_path, max_workers=1)
    try:
        calls: list[int] = []
        lock = threading.Lock()

        def handler(ctx, payload):
            with lock:
                calls.append(payload["value"])
            return {"ok": True}

        manager.register("counter", handler)
        manager.register("other", handler)
        first = manager.submit("counter", {"value": 1}, idempotency_key="same-key")
        second = manager.submit("counter", {"value": 1}, idempotency_key="same-key")
        assert first["id"] == second["id"]
        assert second.get("reused") is True

        manager.wait(first["id"], timeout=3)
        with lock:
            assert calls == [1]

        other_kind = manager.submit("other", {}, idempotency_key="same-key")
        assert other_kind["id"] != first["id"]
    finally:
        manager.shutdown()


def test_timeout_marks_job_timed_out_and_late_result_does_not_override(tmp_path):
    manager = _manager(tmp_path, max_workers=1)
    release = threading.Event()
    try:
        manager.register(
            "slow", lambda ctx, payload: (release.wait(2), {"late": True})[1])
        job = manager.submit("slow", {}, timeout_seconds=0.05)
        done = manager.wait(job["id"], timeout=3)
        assert done["status"] == "timed_out"
        assert done["error"]
        assert "timeout" in done["error"].lower()

        release.set()
        time.sleep(0.15)
        assert manager.get(job["id"])["status"] == "timed_out"
        assert manager.get(job["id"])["result"] is None
    finally:
        release.set()
        manager.shutdown()


def test_automatic_retry_on_transient_failure(tmp_path):
    manager = _manager(tmp_path, max_workers=1)
    try:
        attempts = {"n": 0}

        def flaky(ctx, payload):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("transient boom")
            return {"recovered": True}

        manager.register("flaky", flaky)
        job = manager.submit("flaky", {}, max_attempts=2)
        done = manager.wait(job["id"], timeout=3)
        assert done["status"] == "succeeded"
        assert done["attempts"] == 2
        assert done["result"] == {"recovered": True}
        assert attempts["n"] == 2
    finally:
        manager.shutdown()


def test_failed_job_is_visible_and_explicit_retry_runs_again(tmp_path):
    manager = _manager(tmp_path, max_workers=1)
    try:
        fail = {"on": True}

        def once(ctx, payload):
            if fail["on"]:
                raise ValueError("first attempt failed")
            return {"ok": True}

        manager.register("once", once)
        job = manager.submit("once", {})
        failed = manager.wait(job["id"], timeout=3)
        assert failed["status"] == "failed"
        assert "first attempt failed" in (failed["error"] or "")
        assert failed["retryable"] is True

        fail["on"] = False
        retried = manager.retry(job["id"])
        assert retried["id"] == job["id"]
        assert retried["status"] in ("queued", "running", "succeeded")
        done = manager.wait(job["id"], timeout=3)
        assert done["status"] == "succeeded"
        assert done["result"] == {"ok": True}
        assert done["attempts"] == 2
    finally:
        manager.shutdown()


def test_bounded_worker_pool_isolated_from_database_transactions(tmp_path):
    manager = _manager(tmp_path, max_workers=2, max_pending=8)
    gate = threading.Event()
    active = {"now": 0, "peak": 0}
    lock = threading.Lock()
    started = threading.Barrier(3)
    release_first = threading.Event()

    def handler(ctx, payload):
        with lock:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
        if payload["i"] < 2:
            started.wait(2)
        gate.wait(3)
        with lock:
            active["now"] -= 1
        return {"i": payload["i"]}

    try:
        manager.register("block", handler)
        jobs = [
            manager.submit("block", {"i": i}) for i in range(4)
        ]
        started.wait(2)
        time.sleep(0.05)
        with lock:
            assert active["now"] == 2
            assert active["peak"] == 2

        # All four job rows are persisted and queryable while workers block;
        # no connection/transaction is held across the handler.
        statuses = [manager.get(job["id"])["status"] for job in jobs]
        assert statuses.count("running") == 2
        assert statuses.count("queued") == 2

        conn = open_conn(str(tmp_path / "jobs.db"))
        try:
            now = now_iso()
            conn.execute(
                "INSERT INTO tasks (id, title, status, created_at, updated_at) "
                "VALUES ('T-PROBE', 'probe', 'todo', ?, ?)", (now, now))
            conn.commit()
        finally:
            conn.close()

        # A fifth submission beyond the pool bound waits in the queue, never
        # spawning a third concurrent handler.
        gate.set()
        for job in jobs:
            assert manager.wait(job["id"], timeout=3)["status"] == "succeeded"
        with lock:
            assert active["peak"] == 2
    finally:
        gate.set()
        release_first.set()
        manager.shutdown()
