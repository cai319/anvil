"""物理删除任务：先为参与角色固化知识快照，再清理该任务的运行时资源。"""
from __future__ import annotations

from anvil import config
from anvil.db import connect
from anvil.services import clarification_ledger
from anvil.services import daemon as daemon_service
from anvil.services import tasks as tasks_service
from anvil.util import now_iso


def test_delete_task_snapshots_knowledge_before_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "delete.db"))
    task = tasks_service.create(conn, title="即将删除的任务")
    tid = task["id"]
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-DEL', 'dev', ?, 'running', ?)", (tid, now))
    conn.execute(
        "INSERT INTO role_task_sessions "
        "(role_slug, task_key, session_id, status, created_at, updated_at) "
        "VALUES ('dev', ?, 'sid-dev', 'idle', ?, ?)", (tid, now, now))
    conn.execute(
        "INSERT INTO board_drafts (id, goal, tree_json, status, created_at, "
        "source_task, kind) VALUES ('D-DEL','待审批草案','{}','pending',?,?,'workflow')",
        (now, tid))
    conn.commit()
    tasks_service.comment(conn, tid, "dev", "关键结论：删除前必须保留")

    assert tasks_service.delete(conn, tid, force=True, role="human") is True

    snapshots = list(
        (config.AGENTS_DIR / "dev" / "notes" / "knowledge" / tid)
        .glob("*task-deleted*.md"))
    assert len(snapshots) == 1
    body = snapshots[0].read_text(encoding="utf-8")
    assert "关键结论：删除前必须保留" in body
    assert "task-deleted" in body

    # 角色本任务资源清理：槽、run、claim、inbox cursor 都不应残留
    assert conn.execute(
        "SELECT 1 FROM role_task_sessions WHERE role_slug='dev' AND task_key=?",
        (tid,)).fetchone() is None
    assert conn.execute("SELECT 1 FROM runs WHERE task_id=?", (tid,)).fetchone() is None
    assert conn.execute(
        "SELECT 1 FROM task_role_claims WHERE task_id=?", (tid,)).fetchone() is None
    assert conn.execute(
        "SELECT 1 FROM role_inbox_cursors WHERE task_id=?", (tid,)).fetchone() is None
    draft = conn.execute(
        "SELECT status, decided_at FROM board_drafts WHERE id='D-DEL'").fetchone()
    assert draft["status"] == "rejected"
    assert draft["decided_at"] is not None
    audit = conn.execute(
        "SELECT role_slug, payload_json FROM audit "
        "WHERE task_id=? AND action='delete'",
        (tid,)).fetchone()
    assert audit is not None
    # 删除者身份不能被参与 run 的角色覆盖（RTP-8FD）。
    assert audit["role_slug"] == "human"
    assert '"consolidated_roles": ["dev"]' in audit["payload_json"]
    conn.close()


def test_force_delete_archives_delegation_children(tmp_path, monkeypatch):
    """删除父任务时委派子任务关闭并归档，不再被提升为大厅顶层任务。"""
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "delete-delegation.db"))
    parent = tasks_service.create(conn, title="父任务")
    tid = parent["id"]
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,type,status,parent_id,parent_step_id,"
        "parent_workflow_id,parent_execution_no,created_at,updated_at) "
        "VALUES ('T-DELEG','委派','delegation','in_progress',?,?,?,?,?,?)",
        (tid, "S1", "WF-OLD", 1, now, now))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-DELEG','dev','T-DELEG','running',?)", (now,))
    conn.execute(
        "INSERT INTO task_role_claims (task_id, role_slug, status, updated_at) "
        "VALUES ('T-DELEG','dev','working',?)", (now,))
    conn.commit()

    assert tasks_service.delete(conn, tid, force=True) is True

    child = conn.execute(
        "SELECT parent_id, parent_step_id, parent_workflow_id, status, archived_at "
        "FROM tasks WHERE id='T-DELEG'").fetchone()
    assert child["parent_id"] == tid
    assert child["parent_step_id"] is None
    assert child["parent_workflow_id"] is None
    assert child["status"] == "closed"
    assert child["archived_at"] is not None
    run = conn.execute(
        "SELECT status FROM runs WHERE id='R-DELEG'").fetchone()
    assert run["status"] == "abandoned"
    claim = conn.execute(
        "SELECT status FROM task_role_claims WHERE task_id='T-DELEG'").fetchone()
    assert claim["status"] == "released"
    conn.close()


def test_force_delete_clears_child_delegation_scope_and_runtime_rows(
        tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "delete2.db"))
    parent = tasks_service.create(conn, title="父任务")
    tid = parent["id"]
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,parent_id,parent_step_id,"
        "parent_workflow_id,parent_execution_no,created_at,updated_at) "
        "VALUES ('T-CHILD','子任务','todo',?,?,?,?,?,?)",
        (tid, "S1", "WF-OLD", 1, now, now))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-LEASE','dev',?,'running',?)", (tid, now))
    conn.execute(
        "INSERT INTO leases (id, resource_type, resource_key, holder, run_id, "
        "acquired_at) VALUES ('L-1','step','S1','dev','R-LEASE',?)", (now,))
    conn.execute(
        "INSERT INTO wake_requests (task_id, role_slug, reason, note, created_at) "
        "VALUES (?, 'dev', 'x', 'x', ?)", (tid, now))
    conn.execute(
        "INSERT INTO events (ts, event_type, task_id) VALUES (?, 'x', ?)",
        (now, tid))
    conn.execute(
        "INSERT INTO context_manifests (role_slug, task_id, kind, budget_chars, "
        "total_chars, created_at) VALUES ('dev', ?, 'cic', 1, 0, ?)", (tid, now))
    conn.execute(
        "INSERT INTO action_cards (id, role_slug, task_id, kind, created_at) "
        "VALUES ('A-1','dev',?,'task.cancel',?)", (tid, now))
    conn.commit()

    assert tasks_service.delete(conn, tid, force=True) is True

    child = conn.execute(
        "SELECT parent_id, parent_step_id, parent_workflow_id, "
        "parent_execution_no FROM tasks WHERE id='T-CHILD'").fetchone()
    assert child["parent_id"] is None
    assert child["parent_step_id"] is None
    assert child["parent_workflow_id"] is None
    assert child["parent_execution_no"] is None
    for table, column in (
        ("wake_requests", "task_id"), ("events", "task_id"),
        ("context_manifests", "task_id"), ("action_cards", "task_id"),
    ):
        assert conn.execute(
            f"SELECT 1 FROM {table} WHERE {column}=?", (tid,)).fetchone() is None
    assert conn.execute("SELECT 1 FROM leases WHERE id='L-1'").fetchone() is None
    conn.close()


def test_force_delete_clears_clarification_ledger(tmp_path, monkeypatch):
    """Hard task deletion leaves no clarification ledger rows (incl. answers
    tied to the task's activities)."""
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "delete-clarify.db"))
    task = tasks_service.create(conn, title="删除澄清记录")
    tid = task["id"]
    now = now_iso()
    conn.execute(
        "INSERT INTO activities (task_id, kind, payload_json, created_at) "
        "VALUES (?, 'mention', '{}', ?)", (tid, now))
    activity_id = int(conn.execute(
        "SELECT last_insert_rowid() AS id").fetchone()["id"])
    clarification_ledger.record_round(
        conn, tid,
        questions=[{"id": "scope", "text": "范围？",
                    "dimension": "constraints", "blocking": False,
                    "options": [{"key": "A", "text": "甲"},
                                {"key": "B", "text": "乙"}]}],
        run_id="run-del", source_activity_id=activity_id)
    clarification_ledger.record_answers(
        conn, tid, answers=[{"question_id": "scope", "option": "A"}],
        source_activity_id=activity_id)
    clarification_ledger.record_brief_delta(
        conn, tid, from_version=1, to_version=2,
        old_brief={"goal": "旧目标"}, new_brief={"goal": "新目标"})
    conn.execute(
        "INSERT INTO clarification_question_records "
        "(id, task_id, source, source_key, question_id, ordinal, text, "
        " status, blocking, proposed_by, created_at, updated_at) "
        "VALUES ('q-del', ?, 'legacy', 'legacy:x', 'q-del', 1, '问题', "
        " 'open', 0, 'cindy', ?, ?)", (tid, now, now))
    conn.commit()

    ledger_tables = (
        "clarification_rounds", "clarification_questions",
        "clarification_answers", "clarification_brief_deltas",
        "clarification_question_records")
    for table in ledger_tables:
        assert conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE task_id=?", (tid,)
        ).fetchone()["n"] > 0, table

    assert tasks_service.delete(conn, tid, force=True, role="human") is True

    for table in ledger_tables:
        assert conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE task_id=?", (tid,)
        ).fetchone()["n"] == 0, table
    # The answer row tied to the (cascade-deleted) activity is gone too.
    assert conn.execute(
        "SELECT 1 FROM clarification_answers WHERE source_activity_id=?",
        (activity_id,)).fetchone() is None
    conn.close()


def test_delete_removes_workspace_worktree_and_logs_inline_without_manager(
        tmp_path, monkeypatch):
    """Direct service callers keep synchronous cleanup; stronger assertions."""
    from pathlib import Path

    from anvil.services import task_workspace

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "delete-artifacts.db"))
    try:
        task = tasks_service.create(conn, title="清理文件")
        tid = task["id"]
        ws = task_workspace.ensure(conn, tid)
        workspace = Path(ws["path"])
        (workspace / "work").mkdir(parents=True, exist_ok=True)
        (workspace / "work" / "a.txt").write_text("a", encoding="utf-8")
        run_id = "R-ART"
        worktree = data / "worktrees" / run_id
        worktree.mkdir(parents=True)
        (worktree / "x").write_text("x", encoding="utf-8")
        log_path = data / "agents" / "dev" / "logs" / f"run-{run_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("log\n", encoding="utf-8")
        now = now_iso()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "worktree_path, log_path) VALUES (?,?,?, 'completed', ?,?,?)",
            (run_id, "dev", tid, now, str(worktree), str(log_path)))
        conn.commit()

        assert tasks_service.delete(conn, tid, force=True, role="human") is True
        assert not workspace.exists()
        assert not worktree.exists()
        assert not log_path.exists()
        assert tasks_service.get(conn, tid) is None
    finally:
        conn.close()


def test_orphan_cleanup_reclaims_deleted_workspace_and_orphan_worktree(
        tmp_path, monkeypatch):
    """#453 fallback: HistoryRetention matches deleted workspaces/worktrees."""
    from pathlib import Path

    from anvil.services import history_retention, task_workspace

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    conn = connect(str(tmp_path / "delete-fallback.db"))
    try:
        task = tasks_service.create(conn, title="待清理")
        tid = task["id"]
        ws = task_workspace.ensure(conn, tid)
        workspace = Path(ws["path"])
        (workspace / "work").mkdir(parents=True, exist_ok=True)
        (workspace / "work" / "a.txt").write_text("a", encoding="utf-8")
        task_workspace.mark_deleted(conn, tid)
        conn.execute("DELETE FROM tasks WHERE id=?", (tid,))
        orphan_wt = data / "worktrees" / "R-GONE"
        orphan_wt.mkdir(parents=True)
        (orphan_wt / "x").write_text("x", encoding="utf-8")
        conn.commit()

        result = history_retention.cleanup_orphans(conn)
        assert tid in result["removed"]["task_workspaces"]
        assert "R-GONE" in result["removed"]["worktrees"]
        assert result["worktrees"] == 1
        assert not workspace.exists()
        assert not orphan_wt.exists()
        second = history_retention.cleanup_orphans(conn)
        assert second["task_workspaces"] == 0
        assert second["worktrees"] == 0
    finally:
        conn.close()


def test_background_delete_cleanup_owns_persistence_and_file_removal(
        tmp_path, monkeypatch):
    """Service seam owns async DB state transition + filesystem cleanup plan."""
    from pathlib import Path

    from anvil.services import (
        background_jobs, role_space, task_paths, task_workspace,
    )

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    db_path = str(tmp_path / "delete-bg-service.db")
    conn = connect(db_path)
    manager = None
    try:
        task = tasks_service.create(conn, title="异步清理服务")
        tid = task["id"]
        ws = task_workspace.ensure(conn, tid)
        workspace = Path(ws["path"])
        (workspace / "work").mkdir(parents=True, exist_ok=True)
        (workspace / "work" / "a.txt").write_text("a", encoding="utf-8")
        run_id = "R-BG-DEL"
        worktree = task_paths.run_worktree_path(run_id)
        worktree.mkdir(parents=True)
        (worktree / "checkout.txt").write_text("wt", encoding="utf-8")
        log_path = task_paths.run_log_path("dev", run_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("log\n", encoding="utf-8")
        home = task_paths.run_home_path("dev", run_id)
        home.mkdir(parents=True)
        (home / "instruction.md").write_text("home", encoding="utf-8")
        now = now_iso()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "worktree_path, log_path) VALUES (?,?,?, 'completed', ?,?,?)",
            (run_id, "dev", tid, now, str(worktree), str(log_path)))
        conn.commit()

        manager = background_jobs.BackgroundJobManager(
            db_path, max_workers=1)
        sink: dict = {}
        assert tasks_service.delete(
            conn, tid, force=True, role="human",
            manager=manager, cleanup_sink=sink) is True

        # Persistence details owned by the service seam.
        assert conn.execute(
            "SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone() is None
        row = conn.execute(
            "SELECT status FROM task_workspaces WHERE task_id=?", (tid,)
        ).fetchone()
        assert row is not None and row["status"] == "deleted"
        job_id = sink.get("job_id")
        assert job_id
        assert sink["job"]["kind"] == background_jobs.KIND_TASK_DELETE_CLEANUP

        done = manager.wait(job_id, timeout=5)
        assert done["status"] == "succeeded", done
        assert done["result"]["task_id"] == tid
        assert not workspace.exists()
        assert not worktree.exists()
        assert not log_path.exists()
        assert not home.exists()
        # Orphan/immutable snapshot storage remains usable (ADR-0021).
        assert role_space.run_home_path("dev", run_id) == home
    finally:
        if manager is not None:
            manager.shutdown()
        conn.close()


def test_background_cleanup_failure_is_visible_and_retryable_at_service_seam(
        tmp_path, monkeypatch):
    from pathlib import Path

    from anvil.services import (
        background_jobs, task_cleanup, task_paths, task_workspace,
    )

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    db_path = str(tmp_path / "delete-bg-retry.db")
    conn = connect(db_path)
    manager = None
    try:
        task = tasks_service.create(conn, title="异步清理失败重试")
        tid = task["id"]
        ws = task_workspace.ensure(conn, tid)
        workspace = Path(ws["path"])
        (workspace / "work").mkdir(parents=True, exist_ok=True)
        (workspace / "work" / "a.txt").write_text("a", encoding="utf-8")
        run_id = "R-BG-FAIL"
        worktree = task_paths.run_worktree_path(run_id)
        worktree.mkdir(parents=True)
        (worktree / "checkout.txt").write_text("wt", encoding="utf-8")
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "worktree_path) VALUES (?,?,?, 'completed', ?,?)",
            (run_id, "dev", tid, now_iso(), str(worktree)))
        conn.commit()

        original = task_cleanup.remove_path
        fail = {"on": True}

        def flaky_remove(path):
            if fail["on"]:
                raise OSError("simulated filesystem failure")
            return original(path)

        monkeypatch.setattr(task_cleanup, "remove_path", flaky_remove)
        manager = background_jobs.BackgroundJobManager(
            db_path, max_workers=1)
        sink: dict = {}
        assert tasks_service.delete(
            conn, tid, force=True, role="human",
            manager=manager, cleanup_sink=sink) is True
        failed = manager.wait(sink["job_id"], timeout=5)
        assert failed["status"] == "failed"
        assert "simulated filesystem failure" in (failed["error"] or "")
        assert failed["retryable"] is True
        assert workspace.exists() and worktree.exists()

        fail["on"] = False
        retried = manager.retry(sink["job_id"])
        assert retried["status"] in ("queued", "running", "succeeded")
        done = manager.wait(sink["job_id"], timeout=5)
        assert done["status"] == "succeeded", done
        assert not workspace.exists()
        assert not worktree.exists()
    finally:
        if manager is not None:
            manager.shutdown()
        conn.close()
