"""v1.70 P1-6 / #162：workflow 生命周期临界区缩小与计时。

覆盖：
- 临界区（持进程级全局锁）耗时被按操作记录；
- 只读准备（git 产物校验等）在全局锁之外执行，锁只保护短写事务；
- 回退开关打开时恢复旧的“锁内准备”行为；
- 同一步骤并发提交仍只有一个赢家（CAS + 锁语义不变）。
"""
from __future__ import annotations

import logging
import threading

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_common
from anvil.services.workflow_common import workflow_lifecycle_lock
from anvil.util import ConflictError, now_iso

pytest.importorskip("anvil.graph")


@pytest.fixture(autouse=True)
def _global_lock_scope(monkeypatch):
    """本模块断言 #162 的全局锁路径；#187 起产品默认已切到 task 作用域。"""
    monkeypatch.setattr(config, "WORKFLOW_LOCK_SCOPE", "global")


def _conn(tmp_path):
    conn = connect(str(tmp_path / "lock.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','临界区','todo',?,?)", (now, now))
    for slug in ("qa", "lead"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    return conn


def _db_path(conn) -> str:
    return conn.execute("PRAGMA database_list").fetchone()["file"]


def _running_step_wf(conn, *, artifact: dict | None = None) -> dict:
    step = {"id": "S1", "title": "实现", "role": "dev"}
    if artifact:
        step["artifact"] = artifact
    wf = wf_service.create_workflow(conn, "T1", {"steps": [step]})
    wf_service.advance(
        conn, wf["id"], starter=lambda *a: {"id": "run-S1"})
    return wf_service.get_workflow(conn, wf["id"])


def _blocking_verify(monkeypatch, entered: threading.Event,
                     release: threading.Event) -> None:
    from anvil.services import artifact_gate

    def verify(spec, *, task):
        entered.set()
        assert release.wait(5), "verify was never released"
        return {
            "spec_version": 1, "branch": spec.get("branch"), "commit": "abc1234",
            "expected_commit": None, "repo": task.get("repo"), "files": [],
            "errors": [], "ok": True, "status": "ok",
            "checked_at": now_iso(),
        }

    monkeypatch.setattr(artifact_gate, "verify_spec", verify)


def test_lifecycle_critical_section_duration_is_recorded(tmp_path):
    conn = _conn(tmp_path)
    workflow_common.reset_lifecycle_lock_metrics()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "run-S1"})
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成", run_id="run-S1")

    metrics = workflow_common.lifecycle_lock_metrics()
    assert "advance" in metrics
    assert metrics["advance"]["count"] >= 1
    assert metrics["advance"]["held_ms_total"] >= 0.0
    assert "submit_step" in metrics
    assert metrics["submit_step"]["count"] == 1
    # 计时字段齐全，可被基准脚本消费。
    for key in ("held_ms_total", "held_ms_max", "avg_held_ms",
                "wait_ms_total", "lease_ms_total", "ok"):
        assert key in metrics["submit_step"]
    assert metrics["submit_step"]["last_held_ms"] >= 0.0


def test_readonly_preparation_runs_outside_global_lock(tmp_path, monkeypatch):
    """只读准备阻塞时，另一个任务的 lifecycle 锁仍可获取（全局锁未被占用）。"""
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    wf = _running_step_wf(conn, artifact={"branch": "main"})
    entered = threading.Event()
    release = threading.Event()
    _blocking_verify(monkeypatch, entered, release)

    result: dict = {}

    def submit_in_thread():
        other = connect(db_path)
        try:
            result["wf"] = wf_service.submit_step(
                other, wf["id"], "S1", "dev", "完成", run_id="run-S1")
        except BaseException as exc:  # noqa: BLE001 —— 回传断言
            result["error"] = exc
        finally:
            other.close()

    worker = threading.Thread(target=submit_in_thread)
    worker.start()
    try:
        assert entered.wait(5), "read-only preparation did not start"
        probe = connect(db_path)
        try:
            with workflow_lifecycle_lock(probe, "OTHER-TASK",
                                         required=False, wait_seconds=0.2) as acquired:
                assert acquired is True, (
                    "global lifecycle lock was held during read-only preparation")
        finally:
            probe.close()
    finally:
        release.set()
        worker.join(10)
    conn.close()

    assert "error" not in result, result.get("error")
    step = next(s for s in result["wf"]["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"


def test_flag_off_keeps_preparation_inside_global_lock(tmp_path, monkeypatch):
    """回退开关关闭时恢复旧路径：准备阶段仍占用全局锁，便于前后对比。"""
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    monkeypatch.setattr(config, "WORKFLOW_LOCK_PREPARE_OUTSIDE", False)
    wf = _running_step_wf(conn, artifact={"branch": "main"})
    entered = threading.Event()
    release = threading.Event()
    _blocking_verify(monkeypatch, entered, release)

    result: dict = {}

    def submit_in_thread():
        other = connect(db_path)
        try:
            result["wf"] = wf_service.submit_step(
                other, wf["id"], "S1", "dev", "完成", run_id="run-S1")
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc
        finally:
            other.close()

    worker = threading.Thread(target=submit_in_thread)
    worker.start()
    try:
        assert entered.wait(5)
        probe = connect(db_path)
        try:
            with workflow_lifecycle_lock(probe, "OTHER-TASK",
                                         required=False, wait_seconds=0.2) as acquired:
                assert acquired is False, (
                    "flag-off path should hold the global lock during preparation")
        finally:
            probe.close()
    finally:
        release.set()
        worker.join(10)
    conn.close()

    assert "error" not in result, result.get("error")
    step = next(s for s in result["wf"]["steps"] if s["step_id"] == "S1")
    assert step["status"] == "approved"


def test_review_artifact_verification_runs_outside_global_lock(
        tmp_path, monkeypatch):
    """人工审批的共享分支复验（git）同样不占用全局生命周期锁。"""
    from anvil.services import artifact_gate

    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "G1", "title": "评审", "role": "qa", "gate": True,
        "reviewer": "lead", "artifact": {"branch": "main"}}]})
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "run-G1"})
    wf_service.submit_step(
        conn, wf["id"], "G1", "qa", "完成", run_id="run-G1")

    entered = threading.Event()
    release = threading.Event()

    def verification_for_step(_conn, _wf, _step):
        entered.set()
        assert release.wait(5)
        return {
            "spec_version": 1, "branch": "main", "commit": "abc1234",
            "errors": [], "files": [], "ok": True, "status": "ok",
            "checked_at": now_iso(),
        }

    monkeypatch.setattr(
        artifact_gate, "verification_for_step", verification_for_step)
    result: dict = {}

    def review_in_thread():
        other = connect(db_path)
        try:
            result["wf"] = wf_service.review_step(
                other, wf["id"], "G1", True, "通过")
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc
        finally:
            other.close()

    worker = threading.Thread(target=review_in_thread)
    worker.start()
    try:
        assert entered.wait(5), "artifact verification did not start"
        probe = connect(db_path)
        try:
            with workflow_lifecycle_lock(probe, "OTHER-TASK",
                                         required=False, wait_seconds=0.2) as acquired:
                assert acquired is True, (
                    "global lifecycle lock was held during review verification")
        finally:
            probe.close()
    finally:
        release.set()
        worker.join(10)
    conn.close()

    assert "error" not in result, result.get("error")
    step = next(s for s in result["wf"]["steps"] if s["step_id"] == "G1")
    assert step["status"] == "approved"


def test_concurrent_submit_same_step_only_one_wins(tmp_path):
    """并发提交同一步骤：锁 + CAS 仍然保证只有一个写者成功。"""
    conn = _conn(tmp_path)
    db_path = _db_path(conn)
    wf = _running_step_wf(conn)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def submit_in_thread():
        other = connect(db_path)
        try:
            barrier.wait()
            try:
                wf_service.submit_step(
                    other, wf["id"], "S1", "dev", "完成", run_id="run-S1")
                outcomes.append("ok")
            except ConflictError:
                outcomes.append("conflict")
        finally:
            other.close()

    threads = [threading.Thread(target=submit_in_thread) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert sorted(outcomes) == ["conflict", "ok"]
    row = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert row["status"] == "approved"
    conn.close()


def test_lifecycle_lock_over_threshold_logs_warning(tmp_path, monkeypatch, caplog):
    conn = _conn(tmp_path)
    monkeypatch.setattr(config, "WORKFLOW_LOCK_WARN_MS", 1e-9)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]})

    with caplog.at_level(logging.WARNING,
                         logger="anvil.services.workflow"):
        wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "run-S1"})

    messages = [r.getMessage() for r in caplog.records]
    assert any("workflow lifecycle lock" in m and "held" in m for m in messages)
    conn.close()
