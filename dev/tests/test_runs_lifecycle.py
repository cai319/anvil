"""P0 可靠性：mark_spawned 重置计时、failure_class、suspend_active、heal_stale_runs。"""
from __future__ import annotations

import sqlite3

import pytest

from anvil import run_status
from anvil.db import connect
from anvil.services import runs as runs_service

pytest.importorskip("anvil.graph")  # 与其他测试同口径：无 langgraph 时跳过


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "t.db"))
    yield c
    c.close()


def _mk_run(conn: sqlite3.Connection, rid="R1", role="qa-role", task="T1",
            status="running", sid="pg:999", started="2026-01-01T00:00:00+00:00") -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, native_session_id) "
        "VALUES (?,?,?,?,?,?)", (rid, role, task, status, started, sid),
    )
    conn.commit()


def _run_keys(conn, rid):
    return conn.execute(
        "SELECT slice_key, cycle_key FROM runs WHERE id=?", (rid,)).fetchone()


def test_create_run_writes_cycle_only(conn):
    """#180：run 生命周期只写 cycle_key，legacy 兼容列为空。"""
    run = runs_service.create_run(conn, "qa-role", cycle_key="cycle-a")
    assert run["cycle_key"] == "cycle-a"
    assert run["slice_key"] in (None, "")
    row = _run_keys(conn, run["id"])
    assert row["slice_key"] in (None, "")
    assert row["cycle_key"] == "cycle-a"


def test_create_run_prefers_cycle_key_over_slice_key(conn):
    run = runs_service.create_run(
        conn, "qa-role", cycle_key="new-cycle", slice_key="old-slice")
    assert run["cycle_key"] == "new-cycle"
    assert run["slice_key"] in (None, "")
    assert _run_keys(conn, run["id"])["cycle_key"] == "new-cycle"


def test_create_run_slice_key_fallback_still_works(conn):
    """旧调用点只传 slice_key 时仍按 cycle 语义落库（只写 cycle_key）。"""
    run = runs_service.create_run(conn, "qa-role", slice_key="legacy-cycle")
    assert run["slice_key"] in (None, "")
    assert run["cycle_key"] == "legacy-cycle"
    assert _run_keys(conn, run["id"])["cycle_key"] == "legacy-cycle"


def test_set_status_records_cycle_key_in_event_and_activity(conn):
    """T42：run 生命周期事件以 cycle_key 归属，缺列旧行回退 slice_key。"""
    import json

    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, slice_key, cycle_key) "
        "VALUES ('R1','qa-role','T1','running','2026-01-01T00:00:00+00:00',"
        " 'legacy-slice','new-cycle')")
    conn.commit()

    assert runs_service.set_status(conn, "R1", "suspended") is True

    event = conn.execute(
        "SELECT slice_key, payload_json FROM events "
        "WHERE event_type='run.status_changed'").fetchone()
    payload = json.loads(event["payload_json"])
    # events.slice_key 是 append-only 账本列（保留）；公开 payload 只暴露 cycle_key。
    assert event["slice_key"] == "new-cycle"
    assert payload["cycle_key"] == "new-cycle"
    assert "slice_key" not in payload

    activity = conn.execute(
        "SELECT slice_key, cycle_key FROM activities WHERE kind='run'").fetchone()
    assert activity["slice_key"] in (None, "")
    assert activity["cycle_key"] == "new-cycle"

    timeline = runs_service.run_timeline(conn, "R1")
    assert timeline and timeline[-1]["payload"]["cycle_key"] == "new-cycle"
    assert "slice_key" not in timeline[-1]["payload"]


def test_register_context_overflow_missing_run(conn):
    assert runs_service.register_context_overflow(conn, "NOPE", max_retries=1) == "skip"


def test_handle_context_overflow_pumps_wake_on_retry(tmp_path):
    """main 的溢出回调：retry 时重新 wake 当前 run；超限后不再唤醒。"""
    from anvil.main import _handle_context_overflow

    db_path = str(tmp_path / "w.db")
    conn = connect(db_path)
    _mk_run(conn, rid="R1", status="running", sid="rs:qa-role")
    conn.close()

    class _Orch:
        def __init__(self):
            self.pumped = []

        def pump(self, db_path, run_id, event, payload):
            self.pumped.append((run_id, event))

    orch = _Orch()
    assert _handle_context_overflow(db_path, orch, "R1", "api_error", 1) == "retry"
    assert orch.pumped == [("R1", "wake")]
    assert _handle_context_overflow(db_path, orch, "R1", "api_error", 1) == "failed"
    assert orch.pumped == [("R1", "wake")]  # 超限后不再自动重投


def test_handle_context_overflow_threshold_does_not_consume_budget(tmp_path):
    """主动水位轮换是正常上下文管理，重复多次也不计入溢出失败预算。"""
    from anvil.main import _handle_context_overflow

    db_path = str(tmp_path / "w2.db")
    conn = connect(db_path)
    _mk_run(conn, rid="R1", status="running", sid="rs:qa-role")
    conn.close()

    class _Orch:
        def __init__(self):
            self.pumped = []

        def pump(self, db_path, run_id, event, payload):
            self.pumped.append((run_id, event))

    orch = _Orch()
    for _ in range(5):
        assert _handle_context_overflow(db_path, orch, "R1", "threshold", 1) == "retry"
    conn = connect(db_path)
    try:
        r = runs_service.get_run(conn, "R1")
        assert r["status"] == "created"
        assert r["context_reset_count"] == 0
    finally:
        conn.close()
    assert len(orch.pumped) == 5


def test_mark_spawned_resets_started_at_and_stores_timeout(conn):
    _mk_run(conn, started="2026-01-01T00:00:00+00:00")
    runs_service.mark_spawned(conn, "R1", native_session_id="pg:4242", timeout_seconds=3600)
    r = runs_service.get_run(conn, "R1")
    assert r["native_session_id"] == "pg:4242"
    assert r["timeout_seconds"] == 3600
    assert r["started_at"] > "2026-01-01"  # 已重置为当前时间
    assert r["status"] == "running"


def test_set_status_records_failure_class(conn):
    _mk_run(conn, status="running")
    runs_service.set_status(conn, "R1", "failed", ended_at="2026-01-02T00:00:00+00:00",
                            failure_class="platform_timeout")
    r = runs_service.get_run(conn, "R1")
    assert r["status"] == "failed"
    assert r["failure_class"] == "platform_timeout"
    # 后续状态迁移不清空 failure_class
    runs_service.set_status(conn, "R1", "failed")
    assert runs_service.get_run(conn, "R1")["failure_class"] == "platform_timeout"


def test_register_context_overflow_retries_then_fails(conn):
    """上下文溢出：第一次清会话回 created 自动重投；超过上限判失败并保留归因。"""
    _mk_run(conn, rid="R1", status="running", sid="rs:qa-role")
    assert runs_service.register_context_overflow(conn, "R1", max_retries=1,
                                                  reason="threshold") == "retry"
    r = runs_service.get_run(conn, "R1")
    assert r["status"] == "created"
    assert r["native_session_id"] is None
    assert r["context_reset_count"] == 1

    assert runs_service.register_context_overflow(conn, "R1", max_retries=1,
                                                  reason="threshold") == "failed"
    r2 = runs_service.get_run(conn, "R1")
    assert r2["status"] == "failed"
    assert r2["failure_class"] == "context_overflow"
    assert r2["context_reset_count"] == 2
    assert r2["ended_at"]

    # 终态 run 不再重试
    assert runs_service.register_context_overflow(conn, "R1", max_retries=1) == "skip"


def test_suspend_active_marks_running_suspended(conn, monkeypatch):
    _mk_run(conn, rid="R1", status="running", sid="pg:111")
    _mk_run(conn, rid="R2", status="running", sid=None)      # 挂起等待中的 run
    _mk_run(conn, rid="R3", status="completed", sid="pg:333")  # 终态不动
    terminated: list[str] = []
    monkeypatch.setattr(
        "anvil.platform.factory.get_platform",
        lambda: (type("PM", (), {"terminate": staticmethod(lambda s: terminated.append(s)),
                                  "probe": staticmethod(lambda s: type("P", (), {"alive": True})())})(),),
    )
    n = runs_service.suspend_active(conn)
    assert n == 2
    assert terminated == ["pg:111"]  # 有进程的终止，无进程的只改状态
    assert runs_service.get_run(conn, "R1")["status"] == "suspended"
    assert runs_service.get_run(conn, "R2")["status"] == "suspended"
    assert runs_service.get_run(conn, "R3")["status"] == "completed"
    assert runs_service.get_run(conn, "R1")["ended_at"] is None  # 挂起不是结束


def test_list_runs_active_filter(conn):
    """主页实时看板只取活跃会话（含挂起等待），历史/失败不进列表。"""
    _mk_run(conn, rid="R1", status="running")
    _mk_run(conn, rid="R2", status="completed")
    _mk_run(conn, rid="R3", status="suspended")
    _mk_run(conn, rid="R4", status="failed")
    rows = runs_service.list_runs(conn, statuses=run_status.ACTIVE_RUN_STATUSES)
    assert {r["id"] for r in rows} == {"R1", "R3"}


def test_heal_stale_runs_suspends_orphans(conn, monkeypatch):
    _mk_run(conn, rid="R1", status="running", sid="pg:111")  # 崩溃遗留（进程已死）
    _mk_run(conn, rid="R2", status="projecting", sid=None)
    monkeypatch.setattr(
        "anvil.platform.factory.get_platform",
        lambda: (type("PM", (), {"terminate": staticmethod(lambda s: None),
                                  "probe": staticmethod(lambda s: type("P", (), {"alive": False})())})(),),
    )
    out = runs_service.heal_stale_runs(conn)
    assert out["healed"] == 2
    assert runs_service.get_run(conn, "R1")["status"] == "suspended"
    assert runs_service.get_run(conn, "R2")["status"] == "suspended"


def test_set_status_commit_false_joins_caller_transaction(conn):
    """#183：事务内调用方可以用 commit=False 把状态迁移并入 BEGIN IMMEDIATE。"""
    _mk_run(conn, status="running")
    conn.execute("BEGIN IMMEDIATE")
    assert runs_service.set_status(
        conn, "R1", "completed", ended_at="2026-01-02T00:00:00+00:00",
        from_statuses=run_status.ACTIVE_RUN_STATUSES, commit=False) is True
    conn.rollback()
    row = conn.execute("SELECT status FROM runs WHERE id='R1'").fetchone()
    assert row["status"] == "running"
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE event_type='run.status_changed'"
    ).fetchone()["n"] == 0


def test_abandon_active_runs_for_task_cas_only_active(conn):
    """#183：任务关闭只放弃活跃 run；终态与其它任务的 run 保持不变。"""
    _mk_run(conn, rid="A", task="T1", status="running")
    _mk_run(conn, rid="B", task="T1", status="completed")
    _mk_run(conn, rid="C", task="T2", status="running")
    assert runs_service.abandon_active_runs_for_task(conn, "T1") == 1
    statuses = {
        r["id"]: r["status"]
        for r in conn.execute("SELECT id, status FROM runs").fetchall()
    }
    assert statuses == {"A": "abandoned", "B": "completed", "C": "running"}


def test_set_status_cas_rejects_terminal_revival(conn):
    """failed 不能被并发 turn-result 覆盖回 suspended。"""
    _mk_run(conn, rid="R1", status="failed")
    ok = runs_service.set_status(
        conn, "R1", "suspended", from_statuses=("running",))
    assert ok is False
    assert runs_service.get_run(conn, "R1")["status"] == "failed"


def test_reset_for_redelivery_updates_started_at(conn):
    """redelivery 必须刷新 started_at，旧 monitor 的 process_exit 才会让路。"""
    _mk_run(conn, rid="R1", status="running", sid="rs:qa-role",
            started="2026-01-01T00:00:00+00:00")
    assert runs_service.reset_run_for_redelivery(conn, "R1") == "retry"
    r = runs_service.get_run(conn, "R1")
    assert r["status"] == "created"
    assert r["started_at"] > "2026-01-01"
    assert r["ended_at"] is None


def test_pump_role_exit_only_pumps_current_run(tmp_path):
    """进程退出回调只接受 daemon 传入的 current_run_id，不扫描同角色其它 run。"""
    from anvil.main import _pump_role_exit

    db_path = str(tmp_path / "exit.db")
    conn = connect(db_path)
    _mk_run(conn, rid="R1", status="running")
    _mk_run(conn, rid="R2", status="running")
    conn.close()

    class _Orch:
        def __init__(self):
            self.pumped = []

        def pump(self, db_path, run_id, event, payload):
            self.pumped.append((run_id, event, payload))

    orch = _Orch()
    _pump_role_exit(db_path, orch, "qa-role", 1, "R1")
    assert [x[0] for x in orch.pumped] == ["R1"]
    _pump_role_exit(db_path, orch, "qa-role", 1, None)
    assert len(orch.pumped) == 1


def test_threshold_rotation_breaker_fails_after_limit(tmp_path):
    """连续 threshold 轮换超过上限 → failed，不再无限 wake。"""
    from anvil.main import _handle_context_overflow

    db_path = str(tmp_path / "loop.db")
    conn = connect(db_path)
    _mk_run(conn, rid="R1", status="running", sid="rs:qa-role")
    conn.close()

    class _Orch:
        def __init__(self):
            self.pumped = []

        def pump(self, db_path, run_id, event, payload):
            self.pumped.append((run_id, event))

    orch = _Orch()
    outcomes = [
        _handle_context_overflow(db_path, orch, "R1", "threshold", 3)
        for _ in range(6)
    ]
    assert outcomes[:5] == ["retry"] * 5
    assert outcomes[5] == "failed"
    assert len(orch.pumped) == 5
    check = connect(db_path)
    try:
        r = runs_service.get_run(check, "R1")
        assert r["status"] == "failed"
        assert r["failure_class"] == "context_rotation_loop"
    finally:
        check.close()


# ---- Ticket #21：重启不是 agent 失败 ----------------------------------------

def test_suspend_active_marks_system_restart_without_budget(conn, monkeypatch):
    """干净停机挂起：system_restart、无失败归因/结束时间、不消耗恢复预算。"""
    _mk_run(conn, rid="R1", status="running", sid="pg:111")
    conn.execute("UPDATE runs SET recovery_count=2 WHERE id='R1'")
    conn.commit()
    monkeypatch.setattr(
        "anvil.platform.factory.get_platform",
        lambda: (type("PM", (), {"terminate": staticmethod(lambda s: None),
                                  "probe": staticmethod(lambda s: type("P", (), {"alive": True})())})(),),
    )
    assert runs_service.suspend_active(conn) == 1
    r = runs_service.get_run(conn, "R1")
    assert r["status"] == "suspended"
    assert r["suspend_kind"] == runs_service.SUSPEND_SYSTEM_RESTART
    assert r["failure_class"] is None
    assert r["ended_at"] is None
    assert r["recovery_count"] == 2  # 重启不是失败，不消费预算


def test_heal_stale_runs_marks_system_restart(conn, monkeypatch):
    """崩溃遗留的活跃 run 启动自愈为 system_restart（可自动恢复）。"""
    _mk_run(conn, rid="R1", status="running", sid="pg:111")
    monkeypatch.setattr(
        "anvil.platform.factory.get_platform",
        lambda: (type("PM", (), {"terminate": staticmethod(lambda s: None),
                                  "probe": staticmethod(lambda s: type("P", (), {"alive": False})())})(),),
    )
    assert runs_service.heal_stale_runs(conn)["healed"] == 1
    r = runs_service.get_run(conn, "R1")
    assert r["status"] == "suspended"
    assert r["suspend_kind"] == runs_service.SUSPEND_SYSTEM_RESTART
    assert r["failure_class"] is None
    assert r["ended_at"] is None


def test_pump_role_exit_skips_during_shutdown(tmp_path):
    """停机期间 reader 泵出的 process_exit 不得把 run 判死。"""
    from anvil import shutdown as shutdown_service
    from anvil.main import _pump_role_exit

    db_path = str(tmp_path / "shutdown.db")
    conn = connect(db_path)
    _mk_run(conn, rid="R1", status="running")
    conn.close()

    class _Orch:
        def __init__(self):
            self.pumped = []

        def pump(self, db_path, run_id, event, payload):
            self.pumped.append((run_id, event, payload))

    orch = _Orch()
    shutdown_service.begin_shutdown()
    _pump_role_exit(db_path, orch, "qa-role", 143, "R1")
    assert orch.pumped == []


# ---- Terminal transitions (#237) -----------------------------------------


def test_terminal_run_cannot_be_revived_without_explicit_override(conn):
    from anvil.util import ConflictError

    _mk_run(conn, status="failed")
    with pytest.raises(ConflictError):
        runs_service.set_status(conn, "R1", "created")
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "failed"


def test_terminal_run_revival_requires_allow_terminal_source(conn):
    _mk_run(conn, status="failed")
    assert runs_service.set_status(
        conn, "R1", "created", allow_terminal_source=True) is True
    assert conn.execute(
        "SELECT status FROM runs WHERE id='R1'").fetchone()["status"] == "created"


def _recover(conn, mode, limit=2):
    if mode == "rotate":
        return runs_service.reset_run_for_redelivery(conn, "R1", max_rotations=limit)
    if mode == "turn_end":
        return runs_service.note_context_rotation(conn, "R1", max_rotations=limit)
    if mode == "overflow":
        return runs_service.register_context_overflow(conn, "R1", max_retries=limit)
    return runs_service.recover_run_after_session_loss(conn, "R1", max_attempts=limit)


@pytest.mark.parametrize("mode", ["rotate", "turn_end", "overflow", "resume"])
@pytest.mark.parametrize("status,kind", [
    ("submitted", None), ("reviewing", None), ("completed", None),
    ("suspended", "workflow_paused"), ("suspended", "waiting_human"),
])
def test_late_session_signal_preserves_review_and_pause(conn, mode, status, kind):
    _mk_run(conn, status=status)
    conn.execute("UPDATE runs SET suspend_kind=? WHERE id='R1'", (kind,))
    conn.commit()
    before = runs_service.get_run(conn, "R1")
    assert _recover(conn, mode) == "skip"
    assert _recover(conn, mode, limit=0) == "skip"
    assert runs_service.get_run(conn, "R1") == before
    assert not conn.execute("SELECT 1 FROM audit WHERE action LIKE 'session.%'").fetchone()


@pytest.mark.parametrize("mode", ["rotate", "turn_end", "overflow", "resume"])
def test_session_recovery_rolls_back_audit_failure_on_reopen(conn, mode, monkeypatch):
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    _mk_run(conn)
    before = runs_service.get_run(conn, "R1")

    def fail(*args, **kwargs):
        raise sqlite3.IntegrityError("audit unavailable")

    monkeypatch.setattr(runs_service.ledger, "emit_audit", fail)
    with pytest.raises(sqlite3.IntegrityError, match="audit unavailable"):
        _recover(conn, mode, limit=0)
    assert not conn.in_transaction
    reopened = connect(path)
    try:
        assert runs_service.get_run(reopened, "R1") == before
        assert not reopened.execute("SELECT 1 FROM events WHERE run_id='R1'").fetchone()
    finally:
        reopened.close()


@pytest.mark.parametrize("mode", ["rotate", "turn_end", "overflow", "resume"])
def test_session_recovery_respects_outer_transaction(conn, mode):
    _mk_run(conn)
    before = runs_service.get_run(conn, "R1")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE runs SET prompt='outer change' WHERE id='R1'")
    assert _recover(conn, mode) == ("ok" if mode == "turn_end" else "retry")
    conn.rollback()
    assert runs_service.get_run(conn, "R1") == before


@pytest.mark.parametrize("reason", ["threshold", "overflow"])
def test_pending_decision_survives_reopened_session_callback(tmp_path, reason):
    from anvil.main import _handle_context_overflow
    from unittest.mock import Mock

    path = str(tmp_path / "rotate.db")
    db = connect(path)
    wid = _running_slice(db)
    db.execute("INSERT INTO decision_requests "
               "(id,task_id,workflow_id,slice_id,run_id,created_at) "
               "VALUES ('D1','T1',?,'S1','R1','2026-01-01T00:00:00Z')", (wid,))
    db.commit()
    before = runs_service.get_run(db, "R1")
    db.close()
    orch = Mock()
    assert _handle_context_overflow(path, orch, "R1", reason, 1) == "skip"
    orch.pump.assert_not_called()
    db = connect(path)
    try:
        assert runs_service.get_run(db, "R1") == before
        assert db.execute("SELECT state FROM decision_requests WHERE id='D1'").fetchone()[0] == "pending"
    finally:
        db.close()


def _running_slice(conn):
    from anvil.services import workflow
    from tests.conftest import seed_task_row
    from tests.test_slice_evidence_runtime import _flat_definition

    from anvil.services import roles

    seed_task_row(conn)
    for slug in ("dev", "qa"):
        roles.create(conn, slug=slug, display_name=slug, definition={})
    wf = workflow.create_workflow(conn, "T1", _flat_definition())
    workflow.advance(conn, wf["id"], starter=lambda *args: {"id": "R1"})
    _mk_run(conn, role="dev")
    conn.execute("UPDATE runs SET workflow_id=?, step_id='S1' WHERE id='R1'", (wf["id"],))
    conn.commit()
    assert workflow.get_workflow(conn, wf["id"])["steps"][0]["run_id"] == "R1"
    return wf["id"]


@pytest.mark.parametrize("mode", ["rotate", "turn_end", "overflow", "resume"])
def test_session_signal_cannot_restart_a_rebound_step(conn, mode):
    wid = _running_slice(conn)
    from anvil.services import workflow_state

    workflow_state.update_step_fields(conn, wid, "S1", {"run_id": "R2"})
    conn.commit()
    before = runs_service.get_run(conn, "R1")
    assert _recover(conn, mode) == "skip"
    assert runs_service.get_run(conn, "R1") == before
