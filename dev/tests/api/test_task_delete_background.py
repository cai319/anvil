"""#453: task delete returns after DB transition and cleans files asynchronously."""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("anvil.main")
from anvil import config  # noqa: E402
from anvil.db import open_conn  # noqa: E402
from anvil.services import task_cleanup, task_workspace  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, human_headers  # noqa: E402


async def _wait_job(client, job_id: str, *, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"{API}/jobs/{job_id}", headers=human_headers())
        assert r.status_code == 200, r.text
        job = r.json()
        if job["status"] in ("succeeded", "failed", "timed_out", "canceled"):
            return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish")


def _stage_task_with_artifacts(app, tid: str) -> dict:
    conn = open_conn(app.state.db_path)
    try:
        ws = task_workspace.ensure(conn, tid)
        workspace = Path(ws["path"])
        (workspace / "work" / "big.bin").write_text("x" * 1024, encoding="utf-8")
        run_id = f"R-{tid}"
        worktree = Path(config.DATA_DIR) / "worktrees" / run_id
        worktree.mkdir(parents=True, exist_ok=True)
        (worktree / "checkout.txt").write_text("wt", encoding="utf-8")
        log_path = Path(config.AGENTS_DIR) / "dev" / "logs" / f"run-{run_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("log\n", encoding="utf-8")
        now = now_iso()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "worktree_path, log_path) VALUES (?,?,?, 'completed', ?,?,?)",
            (run_id, "dev", tid, now, str(worktree), str(log_path)))
        conn.commit()
        return {
            "run_id": run_id, "workspace": workspace,
            "worktree": worktree, "log_path": log_path,
        }
    finally:
        conn.close()


async def test_delete_transitions_state_before_async_cleanup_finishes(
        client, app, monkeypatch):
    task = await client.post(
        f"{API}/tasks", json={"title": "异步清理任务"},
        headers=human_headers())
    assert task.status_code == 201, task.text
    tid = task.json()["id"]
    paths = _stage_task_with_artifacts(app, tid)

    gate = threading.Event()
    entered = threading.Event()
    original = task_cleanup.remove_path

    def slow_remove(path):
        entered.set()
        gate.wait(5)
        return original(path)

    monkeypatch.setattr(task_cleanup, "remove_path", slow_remove)
    started = time.monotonic()
    deleted = await client.delete(f"{API}/tasks/{tid}", headers=human_headers())
    elapsed = time.monotonic() - started
    assert deleted.status_code == 204, deleted.text
    assert elapsed < 1.5
    job_id = deleted.headers.get("X-Anvil-Job-Id")
    assert job_id
    # DB visibility/no-resurrect semantics hold immediately.
    assert (await client.get(f"{API}/tasks/{tid}", headers=human_headers())).status_code == 404
    assert (await client.get(
        f"{API}/tasks/{tid}/timeline", headers=human_headers())).status_code == 404
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT status FROM task_workspaces WHERE task_id=?", (tid,)
        ).fetchone()
        assert row is not None and row["status"] == "deleted"
        assert conn.execute(
            "SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone() is None
    finally:
        conn.close()
    assert entered.wait(3)
    # Cleanup is still in progress / queued; files still exist until gate.
    job = (await client.get(f"{API}/jobs/{job_id}", headers=human_headers())).json()
    assert job["kind"] == "task.delete_cleanup"
    assert job["status"] == "running"
    assert paths["workspace"].exists()

    gate.set()
    done = await _wait_job(client, job_id)
    assert done["status"] == "succeeded", done
    assert not paths["workspace"].exists()
    assert not paths["worktree"].exists()
    assert not paths["log_path"].exists()
    # No resurrection after cleanup.
    assert (await client.get(f"{API}/tasks/{tid}", headers=human_headers())).status_code == 404


async def test_delete_cleanup_failure_is_visible_and_retryable(
        client, app, monkeypatch):
    task = await client.post(
        f"{API}/tasks", json={"title": "失败可重试清理"},
        headers=human_headers())
    tid = task.json()["id"]
    paths = _stage_task_with_artifacts(app, tid)
    original = task_cleanup.remove_path
    fail = {"on": True}

    def flaky_remove(path):
        if fail["on"]:
            raise OSError("simulated filesystem failure")
        return original(path)

    monkeypatch.setattr(task_cleanup, "remove_path", flaky_remove)
    deleted = await client.delete(f"{API}/tasks/{tid}", headers=human_headers())
    assert deleted.status_code == 204
    job_id = deleted.headers.get("X-Anvil-Job-Id")
    assert job_id
    failed = await _wait_job(client, job_id)
    assert failed["status"] == "failed"
    assert "simulated filesystem failure" in (failed["error"] or "")
    assert failed["retryable"] is True
    assert paths["workspace"].exists()

    fail["on"] = False
    retried = await client.post(
        f"{API}/jobs/{job_id}/retry", headers=human_headers())
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] in ("queued", "running", "succeeded")
    done = await _wait_job(client, job_id)
    assert done["status"] == "succeeded", done
    assert not paths["workspace"].exists()
    assert not paths["worktree"].exists()
    assert not paths["log_path"].exists()


async def test_delete_async_mode_returns_job_handle(client, app):
    task = await client.post(
        f"{API}/tasks", json={"title": "返回 job handle"},
        headers=human_headers())
    tid = task.json()["id"]
    paths = _stage_task_with_artifacts(app, tid)
    deleted = await client.delete(
        f"{API}/tasks/{tid}?async=true", headers=human_headers())
    assert deleted.status_code == 202, deleted.text
    body = deleted.json()
    assert body["task_id"] == tid and body["deleted"] is True
    assert body["kind"] == "task.delete_cleanup"
    assert body["id"] and body["id"] == body["job_id"]
    assert body["status_url"].endswith(body["id"])
    assert body["status"] in ("queued", "running", "succeeded")
    assert (await client.get(f"{API}/tasks/{tid}", headers=human_headers())).status_code == 404
    done = await _wait_job(client, body["id"])
    assert done["status"] == "succeeded", done
    assert not paths["workspace"].exists()
    assert not paths["worktree"].exists()
    assert not paths["log_path"].exists()
