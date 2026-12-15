"""后台调度器测试：派发唤醒→spawn、monitor→process_exit、lease 回收。"""
from __future__ import annotations

import logging
import sqlite3

from anvil import config
from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import daemon as daemon_service
from anvil.util import now_iso

from tests.graph.conftest import make_env


def _seed_todo(env, task_id="T-1"):
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (task_id, "t", "todo", "[]", "[]", "2026-01-01T00:00:00", "2026-01-01T00:00:00"),
    )
    conn.commit()
    conn.close()


def _runs(env):
    conn = open_conn(env["db_path"])
    rows = conn.execute("SELECT * FROM runs ORDER BY started_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def test_tick_dispatches_and_spawns(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTO_DISPATCH", True)  # 显式开启自动派发
    env = make_env(tmp_path, monkeypatch)
    _seed_todo(env, "T-D")
    sched = Scheduler(env["db_path"], env["orch"])
    sched.tick_once()
    assert env["fake"].spawned, "应拉起子进程"
    runs = _runs(env)
    assert any(r["task_id"] == "T-D" and r["status"] == "running" for r in runs)


def test_advance_skips_closed_task(tmp_path, monkeypatch):
    """任务 closed 后不再为 running workflow 创建新 run。"""
    from anvil.services import workflow as wf_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-CLOSED','t','todo','[]','[]','2026-01-01T00:00:00','2026-01-01T00:00:00')")
    conn.commit()
    wf = wf_service.create_workflow(conn, "T-CLOSED", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute("UPDATE tasks SET status='closed' WHERE id='T-CLOSED'")
    conn.commit()
    conn.close()

    Scheduler(env["db_path"], env["orch"]).tick_once()

    runs = _runs(env)
    assert not any(r["task_id"] == "T-CLOSED" for r in runs)
    conn = open_conn(env["db_path"])
    step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    conn.close()
    assert step["status"] == "pending"


def test_advance_skips_in_review_task(tmp_path, monkeypatch):
    """task 在最终评审时不再推进 workflow 步骤。"""
    from anvil.services import workflow as wf_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES "
        "('T-REVIEW','t','todo','[]','[]','2026-01-01T00:00:00','2026-01-01T00:00:00')")
    conn.commit()
    wf = wf_service.create_workflow(conn, "T-REVIEW", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T-REVIEW'")
    conn.commit()
    conn.close()

    Scheduler(env["db_path"], env["orch"]).tick_once()

    runs = _runs(env)
    assert not any(r["task_id"] == "T-REVIEW" for r in runs)
    conn = open_conn(env["db_path"])
    step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    conn.close()
    assert step["status"] == "pending"


def test_advance_isolates_workflow_failures(tmp_path, monkeypatch):
    """一个 workflow 的 advance 异常不阻断同 tick 的其它 workflow。"""
    from anvil.services import workflow as wf_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    for tid in ("T-A", "T-B"):
        conn.execute(
            "INSERT INTO tasks (id, title, status, scope_paths_json, "
            "acceptance_json, created_at, updated_at) VALUES "
            "(?,'t','todo','[]','[]','2026-01-01T00:00:00','2026-01-01T00:00:00')",
            (tid,))
        wf_service.create_workflow(conn, tid, {"steps": [
            {"id": "S1", "title": "x", "role": "dev"}]})
    conn.close()

    calls: list[str] = []
    orig = wf_service.advance

    def flaky(conn, wid, starter=None):
        calls.append(wid)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return orig(conn, wid, starter=starter)

    monkeypatch.setattr(wf_service, "advance", flaky)
    Scheduler(env["db_path"], env["orch"]).tick_once()
    assert len(calls) == 2


def test_finalize_ready_tasks_moves_done_workflow_task_to_review(tmp_path, monkeypatch):
    from anvil.services import workflow as wf_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES "
        "('T-DONE','t','todo','[]','[]','2026-01-01T00:00:00','2026-01-01T00:00:00')")
    conn.commit()
    wf = wf_service.create_workflow(conn, "T-DONE", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wf["id"],))
    conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T-DONE'")
    conn.commit()
    Scheduler(env["db_path"], env["orch"])._finalize_ready_tasks(conn)
    task = conn.execute(
        "SELECT status FROM tasks WHERE id='T-DONE'").fetchone()
    conn.close()
    assert task["status"] == "in_review"


class _RollbackRaises:
    """sqlite3.Connection.rollback 不可赋值：用代理只覆写 rollback 以覆盖 except 分支。"""

    def __init__(self, conn, exc: Exception):
        self._conn = conn
        self._exc = exc

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def rollback(self):
        raise self._exc


def test_finalize_ready_tasks_rollback_error_does_not_mask_failure(
        tmp_path, monkeypatch, caplog):
    """rollback 自身抛 sqlite3.Error 时不得变成 NameError；原失败仍记录。"""
    from anvil.services import workflow as wf_service
    from anvil.scheduler_phases import finalize as finalize_mod

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES "
        "('T-DONE','t','todo','[]','[]','2026-01-01T00:00:00','2026-01-01T00:00:00')")
    conn.commit()
    wf = wf_service.create_workflow(conn, "T-DONE", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wf["id"],))
    conn.execute("UPDATE workflows SET status='done' WHERE id=?", (wf["id"],))
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T-DONE'")
    conn.commit()

    def boom(*_args, **_kwargs):
        raise RuntimeError("finalize failed")

    monkeypatch.setattr(
        finalize_mod.workflow_service, "finalize_task_review_if_ready", boom)
    proxy = _RollbackRaises(conn, sqlite3.Error("no transaction"))

    with caplog.at_level(logging.ERROR, logger="anvil.scheduler"):
        Scheduler(env["db_path"], env["orch"])._finalize_ready_tasks(proxy)
    conn.close()

    # 没有 NameError，且原始失败仍被 logger.exception 记录。
    messages = [rec.getMessage() for rec in caplog.records]
    assert any("finalize ready task failed" in msg for msg in messages), messages


def test_nudge_does_not_overwrite_submitted_step(tmp_path, monkeypatch):
    """nudge 读到 running 后、写 pending 前，若角色已 submit，CAS 必须放弃重置。"""
    from anvil.services import workflow as wf_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES "
        "('T-N','t','todo','[]','[]','2026-01-01T00:00:00','2026-01-01T00:00:00')")
    conn.commit()
    wf = wf_service.create_workflow(conn, "T-N", {"steps": [
        {"id": "S1", "title": "a", "role": "dev"},
        {"id": "S2", "title": "b", "role": "qa"},
    ]})
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='r1', started_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, step_id, workflow_id, "
        "started_at) VALUES ('r1','dev','T-N','completed','S1',?,?)",
        (wf["id"], now))
    conn.commit()

    fired = {"v": False}
    orig_execute = conn.execute

    def hooked_execute(sql, *args, **kwargs):
        params = args[0] if args and isinstance(args[0], (tuple, list)) else args
        if not fired["v"] and isinstance(sql, str) \
                and "SET status=?" in sql \
                and "status IN (?)" in sql \
                and params and params[0] == "pending" \
                and "running" in params:
            fired["v"] = True
            other = open_conn(env["db_path"])
            try:
                wf_service.submit_step(
                    other, wf["id"], "S1", "dev", "完成")
            finally:
                other.close()
        return orig_execute(sql, *args, **kwargs)

    class HookConn:
        def execute(self, sql, *args, **kwargs):
            return hooked_execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(conn, name)

    Scheduler(env["db_path"], env["orch"])._nudge_stalled(HookConn())
    step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    conn.close()
    assert fired["v"] is True
    assert step["status"] == "approved"


def test_monitor_detects_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTO_DISPATCH", True)  # 显式开启自动派发
    env = make_env(tmp_path, monkeypatch)
    _seed_todo(env, "T-M")
    sched = Scheduler(env["db_path"], env["orch"])
    sched.tick_once()  # spawn
    env["fake"].alive = False
    env["fake"].exit_code = 1
    sched.tick_once()  # monitor → process_exit
    runs = _runs(env)
    assert any(r["task_id"] == "T-M" and r["status"] == "failed" for r in runs)


def test_monitor_process_exit_carries_observed_started_at(tmp_path, monkeypatch):
    """monitor 的 process_exit 必须带上探测时的 started_at，供重启后的陈旧事件让路。"""
    monkeypatch.setattr(config, "AUTO_DISPATCH", True)
    env = make_env(tmp_path, monkeypatch)
    _seed_todo(env, "T-O")
    sched = Scheduler(env["db_path"], env["orch"])
    sched.tick_once()  # spawn
    run = next(r for r in _runs(env) if r["task_id"] == "T-O")
    env["fake"].alive = False

    captured = []
    monkeypatch.setattr(
        env["orch"], "pump",
        lambda db, rid, event, payload=None: captured.append((rid, event, payload or {})))
    sched.tick_once()

    exits = [p for rid, event, p in captured if event == "process_exit" and rid == run["id"]]
    assert exits
    assert exits[0]["observed_started_at"] == run["started_at"]


def test_lease_reclaim_abandons_run(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, lease_expires_at, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-L', 't', 'in_progress', 'dev', '2020-01-01T00:00:00', '[]', '[]', '2026-01-01T00:00:00', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) VALUES ('R-L', 'dev', 'T-L', 'running', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()
    sched = Scheduler(env["db_path"], env["orch"])
    sched.tick_once()  # governance.tick 回收过期租约
    conn = open_conn(env["db_path"])
    t = conn.execute("SELECT status FROM tasks WHERE id='T-L'").fetchone()
    r = conn.execute("SELECT status FROM runs WHERE id='R-L'").fetchone()
    conn.close()
    assert t["status"] == "todo"
    assert r["status"] == "abandoned"


def _seed_reconcile_drift(env) -> None:
    """任务 in_review，负责人 run 仍 running，协作角色 run 也 running。"""
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-OWN', 't', 'in_review', 'dev', '[]', '[]', '2026-01-01T00:00:00', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-OWN', 'dev', 'T-OWN', 'running', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-OTHER', 'pm', 'T-OWN', 'running', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()


def _run_status(env, run_id: str) -> str:
    conn = open_conn(env["db_path"])
    try:
        return conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()["status"]
    finally:
        conn.close()


def test_reconcile_steady_state_writes_nothing(tmp_path, monkeypatch):
    """稳态（task in_progress + owner run running）对账不写行、不 pump 图。"""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-OK','t','in_progress','dev','[]','[]','2026-01-01T00:00:00','2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-OK','dev','T-OK','running','2026-01-01T00:00:00')")
    conn.commit()

    class _NoCalls:
        def pump(self, *a, **k):  # pragma: no cover - 不应被调用
            raise AssertionError("steady-state reconcile must not pump")

        def resume_review(self, *a, **k):  # pragma: no cover - 不应被调用
            raise AssertionError("steady-state reconcile must not resume")

    sched = Scheduler(env["db_path"], _NoCalls())
    before = (
        [tuple(r) for r in conn.execute(
            "SELECT id, status, ended_at FROM runs ORDER BY id")],
        [tuple(r) for r in conn.execute(
            "SELECT id, status FROM tasks ORDER BY id")],
        conn.total_changes,
    )
    sched._reconcile(conn)
    after = (
        [tuple(r) for r in conn.execute(
            "SELECT id, status, ended_at FROM runs ORDER BY id")],
        [tuple(r) for r in conn.execute(
            "SELECT id, status FROM tasks ORDER BY id")],
        conn.total_changes,
    )
    conn.close()
    assert after == before


def test_reconcile_is_read_only_and_reports_owner_drift(tmp_path, monkeypatch):
    """#164：稳态 tick 内对账只报告漂移，不自动 pump；报告只认负责人 run。"""
    from anvil.services import reconcile as reconcile_service

    env = make_env(tmp_path, monkeypatch)
    _seed_reconcile_drift(env)

    Scheduler(env["db_path"], env["orch"]).tick_once()

    # 只读：负责人和协作角色的 run 都不被 tick 推进。
    assert _run_status(env, "R-OWN") == "running"
    assert _run_status(env, "R-OTHER") == "running"

    conn = open_conn(env["db_path"])
    try:
        report = reconcile_service.report(conn)
    finally:
        conn.close()
    assert report["counts"]["state_drift"] == 1
    assert [r["run_id"] for r in report["state_drift"]] == ["R-OWN"]


def test_reconcile_legacy_flag_only_submits_owner_run(tmp_path, monkeypatch):
    """回退开关打开时才在 tick 内自动修复，且只 pump 负责人 assignee 的 run。"""
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_RECONCILE_AUTO_REPAIR", True)
    _seed_reconcile_drift(env)

    class _Orch:
        def __init__(self):
            self.pumped: list[tuple[str, str]] = []

        def pump(self, db_path, run_id, event, payload):
            self.pumped.append((run_id, event))

        def resume_review(self, db_path, run_id, approve):  # pragma: no cover
            return False

    orch = _Orch()
    Scheduler(env["db_path"], orch).tick_once()

    assert orch.pumped == [("R-OWN", "submit")]
    assert _run_status(env, "R-OTHER") == "running"


def test_reap_dead_persistent_run(tmp_path, monkeypatch):
    """常驻进程已死但 run 仍 running：超过宽限期强制转 suspended，避免永久卡住。"""
    from anvil.services import daemon as daemon_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-Z', 't', 'in_progress', '[]', '[]', '2026-01-01T00:00:00', '2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, native_session_id, started_at) "
        "VALUES ('R-Z', 'dev', 'T-Z', 'running', 'rs:dev', '2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO role_sessions (role_slug, session_id, status, updated_at) "
        "VALUES ('dev', 'sid', 'dead', '2020-01-01T00:00:00+00:00')")
    conn.commit()

    class _Mgr:
        enabled = True
        def __init__(self):
            self.fresh = []
        @staticmethod
        def status(role):
            return {"alive": False}
        @staticmethod
        def clear_current(role, run_id):
            return True
        def mark_needs_fresh_context(self, role, note="", task_id=None, slice_key=None,
                                     slice_id=None, all_slices=False, stage=None):
            self.fresh.append(role)

    mgr = _Mgr()
    monkeypatch.setattr(daemon_service, "get_manager", lambda: mgr)
    monkeypatch.setattr(config, "RUN_DEAD_GRACE_SECONDS", 60)
    Scheduler(env["db_path"], env["orch"])._reap_dead_runs(conn)
    r = conn.execute("SELECT status FROM runs WHERE id='R-Z'").fetchone()
    conn.close()
    assert r["status"] == "suspended"
    assert mgr.fresh == ["dev"]  # 下次唤醒用全新 CIC 会话


def test_reap_keeps_live_persistent_run(tmp_path, monkeypatch):
    from anvil.services import daemon as daemon_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-LIVE', 't', 'in_progress', '[]', '[]', '2026-01-01T00:00:00', '2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, native_session_id, started_at) "
        "VALUES ('R-LIVE', 'dev', 'T-LIVE', 'running', 'rs:dev', '2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO role_sessions (role_slug, session_id, status, updated_at) "
        "VALUES ('dev', 'sid', 'busy', '2020-01-01T00:00:00+00:00')")
    conn.commit()

    class _Mgr:
        enabled = True
        def __init__(self):
            self.fresh = []
        @staticmethod
        def status(role):
            return {"alive": True, "status": "busy", "current_run_id": "R-LIVE",
                    "queue_len": 0}
        def mark_needs_fresh_context(self, role, note="", task_id=None, slice_key=None,
                                     slice_id=None, all_slices=False, stage=None):
            self.fresh.append(role)

    mgr = _Mgr()
    monkeypatch.setattr(daemon_service, "get_manager", lambda: mgr)
    Scheduler(env["db_path"], env["orch"])._reap_dead_runs(conn)
    r = conn.execute("SELECT status FROM runs WHERE id='R-LIVE'").fetchone()
    conn.close()
    assert r["status"] == "running"
    assert mgr.fresh == []


def test_reap_suspends_run_not_currently_processed(tmp_path, monkeypatch):
    """角色进程活着但空闲、队列为空：这个 running run 已无人处理，也应回收。"""
    from anvil.services import daemon as daemon_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-OLD', 't', 'in_progress', '[]', '[]', '2026-01-01T00:00:00', '2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, native_session_id, started_at) "
        "VALUES ('R-OLD', 'dev', 'T-OLD', 'running', 'rs:dev', '2026-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO role_sessions (role_slug, session_id, status, updated_at) "
        "VALUES ('dev', 'sid', 'idle', '2020-01-01T00:00:00+00:00')")
    conn.commit()

    class _Mgr:
        enabled = True
        def __init__(self):
            self.fresh = []
        @staticmethod
        def status(role):
            return {"alive": True, "status": "idle", "current_run_id": None,
                    "queue_len": 0}
        def mark_needs_fresh_context(self, role, note="", task_id=None, slice_key=None,
                                     slice_id=None, all_slices=False, stage=None):
            self.fresh.append(role)

    mgr = _Mgr()
    monkeypatch.setattr(daemon_service, "get_manager", lambda: mgr)
    Scheduler(env["db_path"], env["orch"])._reap_dead_runs(conn)
    r = conn.execute("SELECT status FROM runs WHERE id='R-OLD'").fetchone()
    conn.close()
    assert r["status"] == "suspended"
    assert mgr.fresh == []  # 进程还活着，不要丢弃健康上下文


def test_reap_orphaned_step_run(tmp_path, monkeypatch):
    """步骤已重排但旧 run 仍活跃 → 结束孤儿 run，解除对同角色的派发阻塞。"""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    old = "2026-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO tasks (id,title,status,scope_paths_json,acceptance_json,created_at,updated_at) "
        "VALUES ('T-O','t','in_progress','[]','[]',?,?)", (old, old))
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES ('W-O','T-O','{}','running',?,?)", (old, old))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,status,run_id,updated_at) "
        "VALUES ('W-O','S1','待重排','dev','pending',NULL,?)", (old,))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,status,run_id,updated_at) "
        "VALUES ('W-O','S2','执行中','dev','running','R-A',?)", (old,))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,step_id,workflow_id) "
        "VALUES ('R-O','dev','T-O','running',?,'S1','W-O')", (old,))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,step_id,workflow_id) "
        "VALUES ('R-A','dev','T-O','running',?,'S2','W-O')", (old,))
    conn.commit()

    Scheduler(env["db_path"], env["orch"])._reap_orphaned_step_runs(conn)

    orphan = conn.execute("SELECT status, ended_at FROM runs WHERE id='R-O'").fetchone()
    active = conn.execute("SELECT status FROM runs WHERE id='R-A'").fetchone()
    assert orphan["status"] == "failed" and orphan["ended_at"]
    assert active["status"] == "running"
    conn.close()


def test_reap_stalled_projecting_run(tmp_path, monkeypatch):
    """projecting 卡住（编排器崩溃窗口）：无会话重投 wake，有会话修正为 running。"""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-P', 't', 'in_progress', '[]', '[]', '2020-01-01T00:00:00', '2020-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, native_session_id, started_at) "
        "VALUES ('R-P', 'dev', 'T-P', 'projecting', NULL, '2020-01-01T00:00:00')")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, native_session_id, started_at) "
        "VALUES ('R-Q', 'dev', 'T-P', 'projecting', 'pg:1', '2020-01-01T00:00:00')")
    conn.commit()

    class _Orch:
        def __init__(self):
            self.pumped = []

        def pump(self, db_path, run_id, event, payload):
            self.pumped.append((run_id, event))

    orch = _Orch()
    Scheduler(env["db_path"], orch)._reap_stalled_phases(conn)
    assert orch.pumped == [("R-P", "wake")]
    q = conn.execute("SELECT status FROM runs WHERE id='R-Q'").fetchone()
    conn.close()
    assert q["status"] == "running"


def test_run_timeout_failed(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, created_at, updated_at) "
        "VALUES ('T-TO', 't', 'todo', '[]', '[]', '2026-01-01T00:00:00', '2026-01-01T00:00:00')"
    )
    # run 已 running 且 started_at 远古（超过 RUN_TIMEOUT_SECONDS）
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, native_session_id, started_at) "
        "VALUES ('R-TO', 'dev', 'T-TO', 'running', 'pg:999', '2020-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()
    sched = Scheduler(env["db_path"], env["orch"])
    sched.tick_once()  # monitor 超时回收 → terminate + process_exit(1) → failed
    conn = open_conn(env["db_path"])
    r = conn.execute("SELECT status FROM runs WHERE id='R-TO'").fetchone()
    conn.close()
    assert r["status"] == "failed"
    assert env["fake"].terminated  # 超时 run 被 terminate

def test_monitor_grace_for_persistent_startup(tmp_path, monkeypatch):
    """常驻进程刚拉起、daemon 尚未登记时，monitor 不能立刻把 run 判死。"""
    env = make_env(tmp_path, monkeypatch)

    class FakeMgr:
        enabled = True

        def status(self, role):
            return {"alive": False, "switching": False, "status": "dead"}

    monkeypatch.setattr(daemon_service, "get_manager", lambda: FakeMgr())
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, native_session_id, started_at) "
        "VALUES ('R-P','dev',NULL,'running','rs:dev',?)", (now_iso(),))
    conn.commit()
    conn.close()

    sched = Scheduler(env["db_path"], env["orch"])
    sched.tick_once()
    assert next(r for r in _runs(env) if r["id"] == "R-P")["status"] == "running"

    # 超过宽限期仍 dead → 才判 agent_exit_process
    conn = open_conn(env["db_path"])
    conn.execute("UPDATE runs SET started_at='2020-01-01T00:00:00+00:00' WHERE id='R-P'")
    conn.commit()
    conn.close()
    sched.tick_once()
    row = next(r for r in _runs(env) if r["id"] == "R-P")
    assert row["status"] == "failed"
    assert row["failure_class"] == "agent_exit_process"


def test_tick_isolates_phase_failures(tmp_path, monkeypatch):
    """单个阶段异常不能中止整轮巡检（其他阶段仍要执行）。"""
    env = make_env(tmp_path, monkeypatch)
    sched = Scheduler(env["db_path"], env["orch"])
    called: list[str] = []

    def boom(_conn):
        raise RuntimeError("phase boom")

    monkeypatch.setattr(sched, "_advance_workflows", boom)
    monkeypatch.setattr(sched, "_pump_created", lambda conn: called.append("pump"))
    monkeypatch.setattr(sched, "_monitor", lambda conn: called.append("monitor"))
    monkeypatch.setattr(sched, "_reap_dead_runs", lambda conn: called.append("reap"))
    sched.tick_once()
    assert called == ["pump", "monitor", "reap"]


def test_awaiting_external_work_blocks_nudge(tmp_path, monkeypatch):
    """派遣/临时切片/角色仍在别处执行时，看门狗不能把原切片拉回来。"""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,scope_paths_json,acceptance_json,"
        "created_at,updated_at) VALUES ('T-E','t','in_progress','[]','[]',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at) "
        "VALUES ('R-E','dev','T-E','suspended',?)", (now,))
    conn.commit()
    sched = Scheduler(env["db_path"], env["orch"])

    assert sched._awaiting_external_work(conn, "R-E", "dev") is False

    # 无关的派遣子任务（open）不能角色级抑制来源 watchdog。
    conn.execute(
        "INSERT INTO tasks (id,title,type,status,parent_id,scope_paths_json,"
        "acceptance_json,created_at,updated_at) "
        "VALUES ('T-D','dispatch','dispatch','in_progress','T-E','[]','[]',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at) "
        "VALUES ('R-DISP','dev','T-D','suspended',?)", (now,))
    conn.commit()
    assert sched._awaiting_external_work(conn, "R-E", "dev") is False

    conn.execute(
        "INSERT INTO task_dispatches "
        "(id,source_task_id,target_task_id,target_role,return_run_id,"
        " reason_code,reason_json,status,created_at,updated_at) "
        "VALUES ('D-E','T-E','T-D','dev','R-E','auto','{}','return_ready',?,?)",
        (now, now))
    conn.commit()
    assert sched._awaiting_external_work(conn, "R-E", "dev") is True
    conn.execute("UPDATE task_dispatches SET status='returned' WHERE id='D-E'")
    conn.commit()
    assert sched._awaiting_external_work(conn, "R-E", "dev") is False

    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,"
        "context_return_run_id,context_return_after_turn) "
        "VALUES ('R-A','dev','T-E','suspended',?,'R-E',1)", (now,))
    conn.commit()
    assert sched._awaiting_external_work(conn, "R-E", "dev") is True
    conn.execute("UPDATE runs SET status='submitted' WHERE id='R-A'")
    conn.commit()
    assert sched._awaiting_external_work(conn, "R-E", "dev") is False
    conn.execute("UPDATE runs SET status='completed' WHERE id='R-A'")
    conn.commit()

    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at) "
        "VALUES ('R-OTHER','dev','T-OTHER','running',?)", (now,))
    conn.commit()
    assert sched._awaiting_external_work(conn, "R-E", "dev") is True
    conn.close()


def test_recover_failed_run_creates_backoff_run(tmp_path, monkeypatch):
    """普通任务 run 失败后自动创建恢复 run（有限次、带失败说明）。"""
    monkeypatch.setattr(config, "RUN_AUTO_RECOVER_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "RUN_AUTO_RECOVER_MAX_AGE_SECONDS", 86400)
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    from datetime import datetime, timedelta, timezone
    now = now_iso()
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    conn.execute(
        "INSERT INTO tasks (id,title,status,scope_paths_json,acceptance_json,"
        "created_at,updated_at) VALUES ('T-R','t','in_progress','[]','[]',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,ended_at,"
        "failure_class) VALUES ('R-F','dev','T-R','failed',?,?, 'agent_exit_1')",
        (now, old))
    conn.commit()

    Scheduler(env["db_path"], env["orch"])._recover_failed_runs(conn)
    new = conn.execute(
        "SELECT * FROM runs WHERE task_id='T-R' AND id<>'R-F'").fetchone()
    assert new is not None
    assert new["status"] == "created"
    assert new["recovery_count"] == 1
    assert new["recovery_of_run_id"] == "R-F"
    assert "自动恢复第 1 次" in (new["wake_note"] or "")
    old = conn.execute("SELECT recovered_by FROM runs WHERE id='R-F'").fetchone()
    assert old["recovered_by"] == new["id"]

    # 同一失败 run 不会被重复恢复。
    Scheduler(env["db_path"], env["orch"])._recover_failed_runs(conn)
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T-R'").fetchone()["n"]
    assert count == 2
    conn.close()


def test_recover_failed_run_skips_workflow_step_and_non_retryable(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,scope_paths_json,acceptance_json,"
        "created_at,updated_at) VALUES ('T-S','t','in_progress','[]','[]',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,ended_at,"
        "step_id,failure_class) VALUES ('R-STEP','dev','T-S','failed',?,?,'S1','x')",
        (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,ended_at,"
        "failure_class) VALUES ('R-HUMAN','dev','T-S','failed',?,?,'human_rejected')",
        (now, now))
    conn.commit()
    sched = Scheduler(env["db_path"], env["orch"])
    sched._recover_failed_runs(conn)
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T-S'").fetchone()["n"]
    assert count == 2
    human = conn.execute(
        "SELECT recovery_exhausted FROM runs WHERE id='R-HUMAN'").fetchone()
    assert human["recovery_exhausted"] == 1
    conn.close()


def test_recover_failed_dispatch_run_before_claim(tmp_path, monkeypatch):
    """派遣 run 在目标角色 claim 前失败：任务仍是 todo，也必须进入自动恢复。"""
    monkeypatch.setattr(config, "RUN_AUTO_RECOVER_MAX_ATTEMPTS", 3)
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    from datetime import datetime, timedelta, timezone
    now = now_iso()
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,scope_paths_json,acceptance_json,"
        "created_at,updated_at) VALUES ('T-SRC','来源','in_progress','task','[]','[]',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,parent_id,scope_paths_json,"
        "acceptance_json,created_at,updated_at) "
        "VALUES ('T-DISP','派遣','todo','dispatch','T-SRC','[]','[]',?,?)",
        (now, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,ended_at,"
        "failure_class,origin) VALUES ('R-DISP','dev','T-DISP','failed',?,?,"
        "'spawn_error','dispatch')", (now, old))
    conn.commit()

    Scheduler(env["db_path"], env["orch"])._recover_failed_runs(conn)

    new = conn.execute(
        "SELECT * FROM runs WHERE task_id='T-DISP' AND id<>'R-DISP'").fetchone()
    assert new is not None
    assert new["status"] == "created"
    assert new["recovery_of_run_id"] == "R-DISP"
    conn.close()


def test_phase_domains_preserve_order_and_budget(tmp_path, monkeypatch):
    """P1.14：阶段收敛为 12 个域入口，顺序必须逐项不变。

    重启恢复是每 tick 的常规阶段且必须早于 advance（#137）。
    """
    env = make_env(tmp_path, monkeypatch)
    sched = Scheduler(env["db_path"], env["orch"])
    domains = sched._phase_domains(None)  # 只构造，不执行
    names = [name for _, phases in domains for name, _ in phases]
    assert names == [
        "resume_restarted_runs",
        "recover_orphan_clarify_runs",
        "governance",
        "advance_workflows",
        "flush_wake_requests",
        "reap_revision_drafts",
        "reconcile_knowledge_completion",
        "backfill_knowledge_harvest",
        "consolidate_lessons",
        "history_retention",
        "rsi_dispatch_reflections",
        "rsi_reap_runs",
        "rsi_soak_check",
        "runtime_proposal_detect",
        "finalize_ready_tasks",
        "resolve_dispatch_returns",
        "retry_dispatch_notifications",
        "resolve_context_returns",
        "recover_failed_runs",
        "pump_created",
        "autoheal",
        "repair_terminal_task_runs",
        "monitor",
        "clear_terminal_role_runs",
        "reap_interrupted_subagents",
        "reap_dead_runs",
        "release_requested_claims",
        "reap_orphaned_step_runs",
        "reap_stalled_phases",
        "reap_context_slots",
        "mention_delivery",
        "cleanup_workspaces",
        "cleanup_run_homes",
        "cleanup_sandbox",
        "self_heal",
        "human_todo_sync",
        "hitl_sla",
        "reconcile",
    ]
    assert len(domains) <= 12
    assert [domain for domain, _ in domains] == [
        "restart_recovery", "governance", "advance", "wake", "maintenance",
        "evolution", "finalize", "dispatch", "recovery", "monitor", "reap",
        "reconcile",
    ]


def test_evolution_detector_creates_runtime_proposal(tmp_path, monkeypatch):
    from anvil.services import runtime_signals  # noqa: F401
    monkeypatch.setattr(config, "RUNTIME_PROPOSAL_DETECTOR", True)
    monkeypatch.setattr(config, "RUNTIME_PROPOSALS_DIR", tmp_path / "rip")
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO runtimes (id, display_name, executable_path, status) "
        "VALUES ('rt-bad','Bad','/missing', 'missing')")
    conn.commit()
    conn.close()
    Scheduler(env["db_path"], env["orch"]).tick_once()
    conn = open_conn(env["db_path"])
    try:
        n = conn.execute("SELECT COUNT(*) FROM runtime_proposals").fetchone()[0]
        assert n == 1
    finally:
        conn.close()


def test_rsi_dispatch_defers_busy_role(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    for i in range(3):
        conn.execute(
            "INSERT INTO events (ts, event_type, actor_type, actor, payload_json) "
            "VALUES (?,?,?,?,?)",
            (now_iso(), "rsi.observation", "system", "dev",
             '{"role":"dev","trigger":"task_done"}'))
    conn.execute(
        "INSERT INTO runs (id, role_slug, status, started_at) "
        "VALUES ('R-BUSY','dev','running',?)", (now_iso(),))
    conn.commit()
    conn.close()
    Scheduler(env["db_path"], env["orch"]).tick_once()
    assert not any(r["origin"] == "rsi_reflect" for r in _runs(env))
    conn = open_conn(env["db_path"])
    try:
        deferred = conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='rsi.deferred'"
        ).fetchone()[0]
        assert deferred == 1
    finally:
        conn.close()


def test_rsi_dispatch_creates_reflection_run(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    for i in range(3):
        conn.execute(
            "INSERT INTO events (ts, event_type, actor_type, actor, payload_json) "
            "VALUES (?,?,?,?,?)",
            (now_iso(), "rsi.observation", "system", "dev",
             '{"role":"dev","trigger":"task_done"}'))
    conn.commit()
    conn.close()
    Scheduler(env["db_path"], env["orch"]).tick_once()
    runs = _runs(env)
    assert any(r["origin"] == "rsi_reflect" and r["role_slug"] == "dev"
               for r in runs)


# ---- Ticket #21：重启不是 agent 失败 ----------------------------------------

def test_monitor_skips_while_shutting_down(tmp_path, monkeypatch):
    """停机标记生效后 monitor 早退：不把已死进程判失败、不消耗恢复预算。"""
    from datetime import datetime, timedelta, timezone

    from anvil import shutdown as shutdown_service
    from anvil.services import runs as runs_service

    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    run = runs_service.create_run(conn, "dev", task_id=None)
    old = (datetime.now(timezone.utc)
           - timedelta(seconds=config.RUN_DEAD_GRACE_SECONDS + 60)).isoformat()
    conn.execute(
        "UPDATE runs SET status='running', native_session_id='pg:12345', "
        "started_at=?, timeout_seconds=3600, recovery_count=0 WHERE id=?",
        (old, run["id"]))
    conn.commit()
    env["fake"].alive = False
    env["fake"].exit_code = 143

    sched = Scheduler(env["db_path"], env["orch"])
    sched.begin_shutdown()
    sched._monitor(conn)
    r = runs_service.get_run(conn, run["id"])
    conn.close()

    assert r["status"] == "running"      # 未被 process_exit 判死
    assert r["failure_class"] is None
    assert r["recovery_count"] == 0      # 未消耗失败/恢复预算


# ---- H7：平台状态自愈 phase ------------------------------------------------

def _seed_orphan_run(env, run_id="R-self-heal", task_id="T-gone"):
    conn = open_conn(env["db_path"])
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES (?, 'dev', ?, 'running', ?)",
            (run_id, task_id, now_iso()))
        conn.commit()
    finally:
        conn.close()


def _run_status(env, run_id):
    conn = open_conn(env["db_path"])
    try:
        return conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]
    finally:
        conn.close()


def _repair_actions(env):
    conn = open_conn(env["db_path"])
    try:
        return [r[0] for r in conn.execute(
            "SELECT action FROM audit WHERE action='reconcile.repair'")]
    finally:
        conn.close()


def test_scheduler_self_heal_flag_off_leaves_orphan_run(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "HITL_SELF_HEAL_ENABLED", False)
    _seed_orphan_run(env)

    Scheduler(env["db_path"], env["orch"]).tick_once()

    assert _run_status(env, "R-self-heal") == "running"
    assert _repair_actions(env) == []


def test_scheduler_self_heal_flag_on_repairs_and_audits(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "HITL_SELF_HEAL_ENABLED", True)
    monkeypatch.setattr(config, "HITL_SELF_HEAL_MAX_PER_TICK", 10)
    _seed_orphan_run(env)

    Scheduler(env["db_path"], env["orch"]).tick_once()

    assert _run_status(env, "R-self-heal") == "abandoned"
    assert _repair_actions(env) == ["reconcile.repair"]


def _seed_overdue_todo(env):
    from anvil.services import human_todos as ht

    conn = open_conn(env["db_path"])
    try:
        # A swept source row must still be derived on the tick: keep the task
        # in final review so ``task_review`` materializes it rather than
        # resolving the seeded todo as predicate-cleared (S7 ownership).
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES ('T-SLA','t','in_review','2020-01-01T00:00:00+00:00',"
            "'2020-01-01T00:00:00+00:00')")
        ht.upsert(
            conn, object_type="task", object_id="T-SLA", action="review",
            kind="l1_gate", source="task_review", task_id="T-SLA",
            now="2020-01-01T00:00:00+00:00")
        conn.commit()
    finally:
        conn.close()


def _sla_audits(env):
    conn = open_conn(env["db_path"])
    try:
        return [r[0] for r in conn.execute(
            "SELECT action FROM audit WHERE action='hitl.sla_overdue'")]
    finally:
        conn.close()


def test_scheduler_hitl_sla_flag_off_writes_no_reminder(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "HITL_SLA_ENABLED", False)
    _seed_overdue_todo(env)

    Scheduler(env["db_path"], env["orch"]).tick_once()

    assert _sla_audits(env) == []


def test_scheduler_hitl_sla_flag_on_emits_one_reminder(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "HITL_SLA_ENABLED", True)
    _seed_overdue_todo(env)

    Scheduler(env["db_path"], env["orch"]).tick_once()

    assert _sla_audits(env) == ["hitl.sla_overdue"]


# ---- L6：pool 整合 phase 的独立 cadence ------------------------------------

def _seed_pending_lesson(env, lid="L-POOL", repo="repo-a"):
    conn = open_conn(env["db_path"])
    try:
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, fields_json, "
            "tags_json, source_task, source_role, repo, status, lifecycle, "
            "created_at, approved_at, fingerprint, dedup_key) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (lid, "池内待审经验。", "标题", "摘要", "{}", "[]", None, None,
             repo, "pending", "active", now_iso(), None, "fp-" + lid, None))
        conn.commit()
    finally:
        conn.close()


def _consolidation_audits(env):
    conn = open_conn(env["db_path"])
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action='lesson.consolidation'"
        ).fetchone()[0]
    finally:
        conn.close()


def test_consolidation_pool_phase_is_not_in_the_15s_slow_phase_set():
    from anvil.scheduler import PHASE_INTERVALS, SLOW_PHASES

    key = "maintenance.consolidate_lessons"
    assert key not in SLOW_PHASES
    assert key in PHASE_INTERVALS


def test_consolidation_pool_phase_runs_on_its_own_hourly_cadence(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_MODE", "shadow")
    monkeypatch.setattr(config, "LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS",
                        3600)
    env = make_env(tmp_path, monkeypatch)
    _seed_pending_lesson(env)

    sched = Scheduler(env["db_path"], env["orch"])
    key = "maintenance.consolidate_lessons"
    now = 10000.0
    sched._monotonic = lambda: now

    sched.tick_once()  # first sighting runs immediately
    assert key in sched.last_phase_timings_ms
    first = _consolidation_audits(env)
    assert first >= 1

    now += 10.0
    sched.tick_once()  # gated: well before the hourly interval
    assert key not in sched.last_phase_timings_ms
    assert _consolidation_audits(env) == first

    now += 3600.0
    sched.tick_once()  # cadence elapsed: phase runs, unchanged card is deduped
    assert key in sched.last_phase_timings_ms
    assert _consolidation_audits(env) == first

    conn = open_conn(env["db_path"])
    conn.execute("UPDATE lessons SET title='改过的标题' WHERE id='L-POOL'")
    conn.commit()
    conn.close()
    now += 3600.0
    sched.tick_once()  # changed candidate is audited again
    assert _consolidation_audits(env) > first
