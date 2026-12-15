"""#451 scheduler maintenance: slow-phase cadence, dirty markers, tick metrics.

The hot tick must only run active work. Maintenance scans (HumanTodo full
derive, self-heal, SLA, cleanup) move to the slow-phase cadence and optional
dirty markers; phase timing + skipped observability and total tick metrics stay
visible. HumanTodo sync keeps ownership/terminal/inbox semantics and writes no
audit/update for unchanged todos.
"""
from __future__ import annotations

import logging

from anvil import config
from anvil.db import open_conn
from anvil.scheduler import PHASE_INTERVALS, SLOW_PHASES, Scheduler
from anvil.services import human_todos, inbox, tasks as tasks_service
from tests.graph.conftest import make_env

OLD = "2020-01-01T00:00:00+00:00"
SLOW_KEYS = (
    "reconcile.human_todo_sync",
    "reconcile.self_heal",
    "reconcile.hitl_sla",
    "reconcile.cleanup_run_homes",
)


def _seed_task(conn, task_id="T-MAINT", status="in_progress"):
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (task_id, "t", status, None, "[]", "[]", OLD, OLD))
    conn.commit()


def _sync_only_scheduler(env, monkeypatch):
    monkeypatch.setattr(config, "SCHEDULER_SLOW_PHASE_INTERVAL", 15.0)
    sched = Scheduler(env["db_path"], env["orch"])
    sched._phase_domains = lambda conn: (
        ("reconcile", (
            ("human_todo_sync", lambda: sched._human_todo_sync(conn)),
        )),
    )
    return sched


def _count(conn, sql, params=()):
    return int(conn.execute(sql, params).fetchone()[0])


def test_maintenance_scans_are_slow_phases_and_active_work_is_hot():
    for key in SLOW_KEYS:
        assert key in SLOW_PHASES, key
    assert "maintenance.consolidate_lessons" in PHASE_INTERVALS
    for key in (
        "recovery.pump_created",
        "monitor.monitor",
        "reconcile.mention_delivery",
        "governance.governance",
    ):
        assert key not in SLOW_PHASES and key not in PHASE_INTERVALS, key


def test_slow_phase_cadence_records_skips_and_tick_metrics(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    sched = _sync_only_scheduler(env, monkeypatch)
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]

    sched.tick_once()
    key = "reconcile.human_todo_sync"
    assert key in sched.last_phase_timings_ms
    assert sched.last_tick_metrics["phases_run"] == 1
    assert sched.last_tick_metrics["phases_skipped"] == 0
    assert sched.last_tick_metrics["total_ms"] == sched.last_tick_ms
    assert sched.last_tick_metrics["slow_phases"] == [key]

    clock["t"] = 5.0
    sched.tick_once()
    assert key not in sched.last_phase_timings_ms
    assert key in sched.last_phase_skipped
    assert sched.last_tick_metrics["phases_run"] == 0
    assert sched.last_tick_metrics["phases_skipped"] == 1
    assert sched.last_tick_metrics["slow_phases"] == []

    clock["t"] = 16.0
    sched.tick_once()
    assert key in sched.last_phase_timings_ms
    assert key not in sched.last_phase_skipped
    assert sched.last_tick_metrics["slow_phases"] == [key]


def test_tick_total_over_threshold_logs_warning(tmp_path, monkeypatch, caplog):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_TICK_WARN_MS", 1e-9)
    sched = _sync_only_scheduler(env, monkeypatch)

    with caplog.at_level(logging.WARNING, logger="anvil.scheduler"):
        sched.tick_once()

    warnings = [r.getMessage() for r in caplog.records
                if "scheduler tick took" in r.getMessage()]
    assert warnings, [r.getMessage() for r in caplog.records]


def test_raw_swept_change_waits_for_cadence_and_unchanged_rerun_audits_nothing(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    conn.close()
    sched = _sync_only_scheduler(env, monkeypatch)
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]

    sched.tick_once()  # baseline: in_progress derives no review todo
    clock["t"] = 5.0
    # Raw write bypasses the dirty marker: cadence must gate the full scan.
    conn = open_conn(env["db_path"])
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T-MAINT'")
    conn.commit()
    conn.close()
    sched.tick_once()
    conn = open_conn(env["db_path"])
    assert _count(conn, "SELECT COUNT(*) FROM human_todos") == 0
    conn.close()

    clock["t"] = 16.0  # cadence elapsed since the baseline run
    sched.tick_once()
    conn = open_conn(env["db_path"])
    assert _count(
        conn, "SELECT COUNT(*) FROM human_todos "
              "WHERE object_type='task' AND object_id='T-MAINT' AND action='review'"
    ) == 1
    before_audit = _count(conn, "SELECT COUNT(*) FROM audit")
    before_updated = conn.execute(
        "SELECT updated_at FROM human_todos").fetchone()[0]
    conn.close()

    clock["t"] = 31.0  # cadence elapsed again; candidate is unchanged
    sched.tick_once()
    conn = open_conn(env["db_path"])
    assert _count(conn, "SELECT COUNT(*) FROM audit") == before_audit
    assert conn.execute(
        "SELECT updated_at FROM human_todos WHERE object_id='T-MAINT'"
    ).fetchone()[0] == before_updated
    conn.close()


def test_write_path_marks_human_todo_sync_dirty_and_runs_before_cadence(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    conn.close()
    sched = _sync_only_scheduler(env, monkeypatch)
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]

    sched.tick_once()
    clock["t"] = 5.0
    conn = open_conn(env["db_path"])
    assert tasks_service.transition_task(conn, "T-MAINT", "in_review")
    conn.commit()
    conn.close()

    sched.tick_once()  # inside the 15s window, but the write marked it dirty
    assert "reconcile.human_todo_sync" in sched.last_phase_timings_ms
    assert "reconcile.human_todo_sync" in sched.last_tick_metrics["dirty_phases"]
    conn = open_conn(env["db_path"])
    assert _count(
        conn, "SELECT COUNT(*) FROM human_todos "
              "WHERE object_type='task' AND object_id='T-MAINT' AND action='review'"
    ) == 1
    conn.close()


def test_dirty_mention_sync_matches_direct_sync_and_inbox_parity(
        tmp_path, monkeypatch):
    def _setup(env):
        conn = open_conn(env["db_path"])
        _seed_task(conn, task_id="T-PARITY")
        tasks_service.mention(
            conn, "T-PARITY", "dev", "human", "请确认发布", need_reply=True)
        conn.commit()
        return conn

    env_a = make_env(tmp_path / "a", monkeypatch)
    conn_a = _setup(env_a)
    sched = _sync_only_scheduler(env_a, monkeypatch)
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]
    sched.tick_once()
    assert "reconcile.human_todo_sync" in sched.last_tick_metrics["dirty_phases"]
    items_a = inbox.collect(conn_a)
    keys_a = conn_a.execute(
        "SELECT object_type, object_id, action, source, state FROM human_todos "
        "ORDER BY object_type, object_id, action").fetchall()
    conn_a.close()

    env_b = make_env(tmp_path / "b", monkeypatch)
    conn_b = _setup(env_b)
    human_todos.sync(conn_b)
    conn_b.commit()
    items_b = inbox.collect(conn_b)
    keys_b = conn_b.execute(
        "SELECT object_type, object_id, action, source, state FROM human_todos "
        "ORDER BY object_type, object_id, action").fetchall()
    conn_b.close()

    assert [tuple(r) for r in keys_a] == [tuple(r) for r in keys_b]
    assert [item["id"] for item in items_a["items"]] == [
        item["id"] for item in items_b["items"]]
    assert any(item["kind"] == "mention" for item in items_a["items"])


def test_terminal_object_still_expires_todo_through_cadence(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn, status="in_review")
    conn.commit()
    conn.close()
    sched = _sync_only_scheduler(env, monkeypatch)
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]

    sched.tick_once()
    conn = open_conn(env["db_path"])
    todo = conn.execute(
        "SELECT id, state FROM human_todos WHERE object_id='T-MAINT'").fetchone()
    assert todo is not None and todo["state"] == "open"
    # Terminal transition marks dirty; the generic scanner must expire it.
    assert tasks_service.transition_task(conn, "T-MAINT", "done")
    conn.commit()
    conn.close()

    clock["t"] = 5.0
    sched.tick_once()
    conn = open_conn(env["db_path"])
    state = conn.execute(
        "SELECT state FROM human_todos WHERE id=?", (todo["id"],)).fetchone()[0]
    conn.close()
    assert state == "expired"
