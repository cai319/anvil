"""ticket #186：workflow 生命周期锁的进程内作用域开关（global | task）。

全局模式保持 v1.70 行为：一个进程级 RLock 串行所有任务。
task 模式按 task_id 分桶：无关任务可并行持锁，同一任务仍串行；跨进程的
per-task DB lease 语义不变。
"""
from __future__ import annotations

import threading

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import workflow as wf_service
from anvil.services import workflow_common
from anvil.services.workflow_common import workflow_lifecycle_lock
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


def _conn(tmp_path):
    conn = connect(str(tmp_path / "lock.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','临界区','todo',?,?)", (now, now))
    conn.commit()
    return conn


def _db_path(conn) -> str:
    return conn.execute("PRAGMA database_list").fetchone()["file"]


def _hold_lock_in_thread(db_path, task_id, entered, release, result,
                         *, required=True, wait_seconds=5.0):
    def worker():
        other = connect(db_path)
        try:
            with workflow_lifecycle_lock(
                    other, task_id, required=required,
                    wait_seconds=wait_seconds) as acquired:
                result["acquired"] = acquired
                entered.set()
                if acquired:
                    result["released"] = release.wait(5)
        except BaseException as exc:  # noqa: BLE001 —— 回传断言
            result["error"] = exc
        finally:
            other.close()

    thread = threading.Thread(target=worker)
    thread.start()
    return thread


def test_unrelated_tasks_hold_task_mode_lock_concurrently(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "task")
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    entered = threading.Event()
    release = threading.Event()
    result: dict = {}
    thread = _hold_lock_in_thread(db_path, "TASK-A", entered, release, result)
    try:
        assert entered.wait(5), "first task never acquired the lock"
        probe = connect(db_path)
        try:
            with workflow_lifecycle_lock(
                    probe, "TASK-B", required=False,
                    wait_seconds=0.5) as acquired:
                assert acquired is True, (
                    "unrelated task could not acquire the lifecycle lock")
        finally:
            probe.close()
    finally:
        release.set()
        thread.join(10)
    conn.close()

    assert "error" not in result, result.get("error")
    assert result.get("acquired") is True
    assert result.get("released") is True


def test_same_task_serializes_in_task_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "task")
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    entered = threading.Event()
    release = threading.Event()
    result: dict = {}
    thread = _hold_lock_in_thread(db_path, "TASK-A", entered, release, result)
    try:
        assert entered.wait(5)
        probe = connect(db_path)
        try:
            with workflow_lifecycle_lock(
                    probe, "TASK-A", required=False,
                    wait_seconds=0.2) as acquired:
                assert acquired is False, (
                    "same task must stay serialized in task mode")
        finally:
            probe.close()
    finally:
        release.set()
        thread.join(10)
    conn.close()
    assert "error" not in result, result.get("error")


def test_global_mode_still_serializes_unrelated_tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "global")
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    entered = threading.Event()
    release = threading.Event()
    result: dict = {}
    thread = _hold_lock_in_thread(db_path, "TASK-A", entered, release, result)
    try:
        assert entered.wait(5)
        probe = connect(db_path)
        try:
            with workflow_lifecycle_lock(
                    probe, "TASK-B", required=False,
                    wait_seconds=0.2) as acquired:
                assert acquired is False, (
                    "global scope must keep the process-wide lock")
        finally:
            probe.close()
    finally:
        release.set()
        thread.join(10)
    conn.close()
    assert "error" not in result, result.get("error")


def test_nested_acquire_reenters_without_second_db_lease(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "task")
    from anvil.services import leases

    calls: list[str] = []
    real_acquire = leases.acquire

    def counting_acquire(conn, kind, key, **kwargs):
        if kind == "workflow":
            calls.append(key)
        return real_acquire(conn, kind, key, **kwargs)

    monkeypatch.setattr(leases, "acquire", counting_acquire)
    conn = _conn(tmp_path)
    workflow_common.reset_lifecycle_lock_metrics()
    try:
        with workflow_lifecycle_lock(conn, "TASK-N", operation="outer"):
            with workflow_lifecycle_lock(conn, "TASK-N", operation="inner"):
                pass
    finally:
        conn.close()

    assert calls == ["lifecycle:TASK-N"]
    metrics = workflow_common.lifecycle_lock_metrics()
    assert metrics["inner"]["reentrant"] == 1


def test_required_false_returns_false_when_same_task_held(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "task")
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    entered = threading.Event()
    release = threading.Event()
    result: dict = {}
    thread = _hold_lock_in_thread(db_path, "TASK-A", entered, release, result)
    try:
        assert entered.wait(5)
        probe = connect(db_path)
        try:
            outcome = None
            with workflow_lifecycle_lock(
                    probe, "TASK-A", required=False,
                    wait_seconds=0.0) as acquired:
                outcome = acquired
            assert outcome is False
        finally:
            probe.close()
    finally:
        release.set()
        thread.join(10)
    conn.close()
    assert "error" not in result, result.get("error")


def test_task_mode_still_records_lifecycle_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "task")
    conn = _conn(tmp_path)
    workflow_common.reset_lifecycle_lock_metrics()
    try:
        with workflow_lifecycle_lock(conn, "TASK-M", operation="task_op"):
            pass
    finally:
        conn.close()
    metrics = workflow_common.lifecycle_lock_metrics()
    assert metrics["task_op"]["count"] == 1
    assert metrics["task_op"]["ok"] == 1
    assert metrics["task_op"]["held_ms_total"] >= 0.0


def test_task_lock_registry_removes_entries_after_last_release(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "task")
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    entered = threading.Event()
    release = threading.Event()
    result: dict = {}
    thread = _hold_lock_in_thread(db_path, "TASK-A", entered, release, result)
    assert entered.wait(5)
    assert "TASK-A" in workflow_common._TASK_LOCKS
    # 另一个任务在 TASK-A 持锁期间未被登记为持锁者。
    probe = connect(db_path)
    try:
        with workflow_lifecycle_lock(probe, "TASK-B") as acquired:
            assert acquired is True
        with workflow_lifecycle_lock(
                probe, "TASK-A", required=False, wait_seconds=0.0) as acquired:
            assert acquired is False
    finally:
        probe.close()
        release.set()
        thread.join(10)
    conn.close()

    assert result.get("released") is True
    assert workflow_common._TASK_LOCKS == {}


def test_unrelated_task_advance_completes_while_other_task_holds_lock(
        tmp_path, monkeypatch):
    """服务层验证：task 模式下 T1 持锁阻塞时，T2 的 advance 仍可完成。"""
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "task")
    conn = _conn(tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T2','并行','todo',?,?)", (now, now))
    conn.commit()
    db_path = _db_path(conn)
    wf1 = wf_service.create_workflow(
        conn, "T1", {"steps": [{"id": "S1", "title": "实现", "role": "dev"}]})
    wf2 = wf_service.create_workflow(
        conn, "T2", {"steps": [{"id": "S1", "title": "实现", "role": "dev"}]})

    from anvil.services import leases

    real_acquire = leases.acquire
    entered = threading.Event()
    release = threading.Event()

    def blocking_acquire(lease_conn, kind, key, **kwargs):
        if kind == "workflow" and key == "lifecycle:T1":
            entered.set()
            assert release.wait(5), "blocked lease was never released"
        return real_acquire(lease_conn, kind, key, **kwargs)

    monkeypatch.setattr(leases, "acquire", blocking_acquire)

    result: dict = {}

    def advance_t1():
        other = connect(db_path)
        try:
            result["wf1"] = wf_service.advance(
                other, wf1["id"], starter=lambda *a: {"id": "run-T1"})
        except BaseException as exc:  # noqa: BLE001 —— 回传断言
            result["error"] = exc
        finally:
            other.close()

    thread = threading.Thread(target=advance_t1)
    thread.start()
    try:
        assert entered.wait(5), "T1 never held its lifecycle lock"
        # T1 阻塞在自己的 DB lease 前，持有的是 T1 的进程内锁；T2 应能完成。
        advanced = wf_service.advance(
            conn, wf2["id"], starter=lambda *a: {"id": "run-T2"})
        assert advanced["busy"] is False, "T2 advance was blocked by T1's lock"
        assert advanced["started"], "T2 advance did not start its step"
        wf2_now = wf_service.get_workflow(conn, wf2["id"])
        step = next(s for s in wf2_now["steps"] if s["step_id"] == "S1")
        assert step["status"] == "running"
    finally:
        release.set()
        thread.join(10)

    assert "error" not in result, result.get("error")
    assert result["wf1"]["busy"] is False
    wf1_now = wf_service.get_workflow(conn, wf1["id"])
    step = next(s for s in wf1_now["steps"] if s["step_id"] == "S1")
    assert step["status"] == "running"
    conn.close()


# --- #187: 默认切到 task；global 保留为显式回退 -----------------------------


def test_default_lock_scope_is_task():
    """产品默认必须是 per-task；global 只作为显式回退值。"""
    assert config.WORKFLOW_LOCK_SCOPE == "task"
    assert workflow_common._lock_scope() == "task"


def test_lock_scope_normalization_only_treats_exact_global_as_global():
    normalize = config.normalize_workflow_lock_scope
    assert normalize("global") == "global"
    assert normalize("GLOBAL") == "global"
    assert normalize(" global ") == "global"
    assert normalize("task") == "task"
    assert normalize("TASK") == "task"


def test_invalid_lock_scope_falls_back_to_default_task(monkeypatch):
    """非法值不报错，确定性回退到默认 task（与未设置一致）。

    只认全字面量 global 为回退；大小写/空白已归一化。拼写错误或其他
    任意值都按默认 task 处理，避免灰度期间因配置 typo 静默回到全局锁。
    """
    for raw in ("", "   ", "bogus", "glboal", "true", None):
        monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", raw)
        assert workflow_common._lock_scope() == "task", raw


def test_explicit_global_selects_legacy_scope(monkeypatch):
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "global")
    assert workflow_common._lock_scope() == "global"


def test_invalid_lock_scope_uses_default_concurrency_behavior(
        tmp_path, monkeypatch):
    """非法配置在行为层等价于默认 task：无关任务可并发持锁。"""
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "not-a-scope")
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    entered = threading.Event()
    release = threading.Event()
    result: dict = {}
    thread = _hold_lock_in_thread(db_path, "TASK-A", entered, release, result)
    try:
        assert entered.wait(5)
        probe = connect(db_path)
        try:
            with workflow_lifecycle_lock(
                    probe, "TASK-B", required=False,
                    wait_seconds=0.5) as acquired:
                assert acquired is True, (
                    "invalid scope must behave like the default (task)")
        finally:
            probe.close()
    finally:
        release.set()
        thread.join(10)
    conn.close()
    assert "error" not in result, result.get("error")
