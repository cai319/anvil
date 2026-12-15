"""#445: bounded per-role delivery queue, backpressure signal, restart recovery."""
from __future__ import annotations

import pytest

from anvil import config, perf_metrics
from anvil import shutdown as shutdown_service
from anvil.db import open_conn
from anvil.services import daemon as daemon_service
from anvil.services import run_delivery
from tests.graph.conftest import make_env, seed_task_run
from tests.graph.test_run_delivery_flow import _busy_role, _setup


class _Plan:
    executable = "claude"
    args_new: list[str] = []
    args_resume: list[str] = []
    ctx: dict = {}
    cwd = "."
    env: dict = {}
    timeout_seconds = 1.0
    model_pool: list[str] = []
    context_window_floor = None
    runtime_id = "claude-code"
    workspace_path = "."
    sandbox_policy: dict = {}
    prompt = "p"
    wake_note = None
    task_id = None
    slice_key = None
    slice_id = None
    stage = None


@pytest.fixture(autouse=True)
def _restore_manager_and_metrics():
    original = daemon_service.get_manager()
    perf_metrics.reset_delivery_queue_stats()
    yield
    try:
        cur = daemon_service.get_manager()
        if cur is not None and cur is not original:
            cur.shutdown()
    except Exception:
        pass
    shutdown_service.reset_shutdown()
    daemon_service.bind_manager(original)
    perf_metrics.reset_delivery_queue_stats()


def _enqueue_all(mgr, conn, runs, priorities=None):
    priorities = priorities or [100 + i for i in range(len(runs))]
    return [
        mgr.enqueue_run_delivery(conn, run["id"], priority=priority)
        for run, priority in zip(runs, priorities)
    ]


def test_queue_max_depth_bounds_memory_persists_overflow_and_signals(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 2)
    mgr, _counters = _setup(env, monkeypatch)
    _busy_role(mgr)
    runs = [seed_task_run(env, f"T-BP{i}") for i in range(5)]
    conn = open_conn(env["db_path"])
    try:
        results = _enqueue_all(mgr, conn, runs)
        role = mgr._role("dev")

        # In-memory queue is bounded to the configured depth; overflow runs
        # remain persisted/queued in the authoritative DB table.
        assert len(role.queue) == 2
        assert [q.run_id for q in role.queue] == [runs[0]["id"], runs[1]["id"]]
        assert all(result["queued"] is True for result in results)
        assert results[0]["queue_backpressure"] is False
        assert results[1]["queue_backpressure"] is False
        assert all(result["queue_backpressure"] is True for result in results[2:])

        persisted = run_delivery.queued_for_role(conn, "dev")
        assert len(persisted) == 5
        assert [row["run_id"] for row in persisted] == [r["id"] for r in runs]
        # One active queue row per run is preserved even under backpressure.
        for run in runs:
            count = conn.execute(
                "SELECT COUNT(*) FROM run_deliveries WHERE run_id=? "
                "AND status IN ('queued','delivering')", (run["id"],)).fetchone()[0]
            assert count == 1

        # Observable signal: metrics gauge + counter + audit episode marker.
        snap = perf_metrics.snapshot()["delivery_queue"]
        assert snap["max_depth"] == 2
        assert snap["roles"]["dev"]["in_memory"] == 2
        assert snap["roles"]["dev"]["persisted"] == 5
        assert snap["roles"]["dev"]["saturated"] is True
        assert snap["backpressure_total"] == 3
        assert snap["last_backpressure"]["run_id"] == runs[-1]["id"]
        audits = conn.execute(
            "SELECT payload_json FROM audit WHERE action='queue.backpressure' "
            "AND role_slug='dev'").fetchall()
        assert len(audits) == 1
    finally:
        conn.close()


def test_backpressure_keeps_highest_priority_items_and_drains_in_order(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 2)
    mgr, _counters = _setup(env, monkeypatch)
    _busy_role(mgr)
    runs = [seed_task_run(env, f"T-PR{i}") for i in range(5)]
    conn = open_conn(env["db_path"])
    try:
        # Later-arriving higher-priority (lower numeric) runs displace the
        # worst in-memory item; every evicted row stays persisted/queued.
        _enqueue_all(mgr, conn, runs, priorities=[50, 40, 30, 20, 10])
        assert [q.run_id for q in mgr._role("dev").queue] == [
            runs[4]["id"], runs[3]["id"]]
        expected = [runs[4]["id"], runs[3]["id"], runs[2]["id"],
                    runs[1]["id"], runs[0]["id"]]
        assert [row["run_id"] for row in
                run_delivery.queued_for_role(conn, "dev")] == expected
    finally:
        conn.close()

    mgr.shutdown()
    shutdown_service.reset_shutdown()
    mgr2 = daemon_service.DaemonManager(env["db_path"], enabled=False)
    daemon_service.bind_manager(mgr2)
    conn = open_conn(env["db_path"])
    try:
        delivered: list[str] = []
        mgr2.on_resolve_delivery = lambda _conn, _rid: _Plan()
        mgr2.on_project = lambda *a, **k: None
        monkeypatch.setattr(
            mgr2, "_switch_context_locked",
            lambda _conn, _role, item: delivered.append(item.run_id) or True)
        for _ in range(10):
            mgr2.reconcile_persisted_deliveries(conn)
            if len(delivered) == len(runs):
                break
        assert delivered == expected
        assert run_delivery.queued_for_role(conn, "dev") == []
    finally:
        conn.close()


def test_overflow_queue_recovers_after_restart_and_drains_once(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 2)
    mgr, _counters = _setup(env, monkeypatch)
    _busy_role(mgr)
    runs = [seed_task_run(env, f"T-RS{i}") for i in range(4)]
    conn = open_conn(env["db_path"])
    try:
        _enqueue_all(mgr, conn, runs)
        assert len(run_delivery.queued_for_role(conn, "dev")) == 4
        assert len(mgr._role("dev").queue) == 2
    finally:
        conn.close()

    mgr.shutdown()
    shutdown_service.reset_shutdown()
    mgr2 = daemon_service.DaemonManager(env["db_path"], enabled=False)
    daemon_service.bind_manager(mgr2)
    conn = open_conn(env["db_path"])
    try:
        role = mgr2._role("dev")
        assert len(role.queue) == 2
        assert [q.run_id for q in role.queue] == [runs[0]["id"], runs[1]["id"]]
        assert len(run_delivery.queued_for_role(conn, "dev")) == 4

        delivered: list[str] = []
        mgr2.on_resolve_delivery = lambda _conn, _rid: _Plan()
        mgr2.on_project = lambda *a, **k: None
        monkeypatch.setattr(
            mgr2, "_switch_context_locked",
            lambda _conn, _role, item: delivered.append(item.run_id) or True)
        for _ in range(10):
            mgr2.reconcile_persisted_deliveries(conn)
            if len(delivered) == len(runs):
                break

        assert delivered == [run["id"] for run in runs]
        assert len(set(delivered)) == len(runs)
        assert run_delivery.queued_for_role(conn, "dev") == []
        for run in runs:
            row = run_delivery.get(conn, run["id"])
            assert row["status"] == "delivered"
            assert row["attempts"] == 1
    finally:
        conn.close()

    mgr3 = daemon_service.DaemonManager(env["db_path"], enabled=False)
    assert mgr3._role("dev").queue == []
    mgr3.shutdown()


def test_cancel_task_drops_overflow_rows_outside_memory_queue(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 1)
    mgr, _counters = _setup(env, monkeypatch)
    _busy_role(mgr)
    first = seed_task_run(env, "T-C1")
    overflow = seed_task_run(env, "T-C2")
    conn = open_conn(env["db_path"])
    try:
        _enqueue_all(mgr, conn, [first, overflow])
        assert [q.run_id for q in mgr._role("dev").queue] == [first["id"]]
        assert len(run_delivery.queued_for_role(conn, "dev")) == 2

        mgr.cancel_task("dev", "T-C2")
        assert not run_delivery.is_queued(conn, overflow["id"])
        assert run_delivery.get(conn, overflow["id"])["dropped_reason"] == (
            "task_cancelled")
        assert run_delivery.is_queued(conn, first["id"])
        assert [q.run_id for q in mgr._role("dev").queue] == [first["id"]]

        restored = daemon_service.DaemonManager(env["db_path"], enabled=False)
        assert [q.run_id for q in restored._role("dev").queue] == [first["id"]]
        restored.shutdown()
    finally:
        conn.close()


def test_waiting_human_overflow_run_is_dropped_without_delivery(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_MAX_DEPTH", 1)
    mgr, _counters = _setup(env, monkeypatch)
    role = _busy_role(mgr)
    first = seed_task_run(env, "T-H1")
    waiting = seed_task_run(env, "T-H2")
    conn = open_conn(env["db_path"])
    try:
        _enqueue_all(mgr, conn, [first, waiting])
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='waiting_human' "
            "WHERE id=?", (waiting["id"],))
        conn.commit()
        assert len(run_delivery.queued_for_role(conn, "dev")) == 2

        delivered: list[str] = []
        mgr.on_resolve_delivery = lambda _conn, _rid: _Plan()
        mgr.on_project = lambda *a, **k: None
        monkeypatch.setattr(
            mgr, "_switch_context_locked",
            lambda _conn, _role, item: delivered.append(item.run_id) or True)
        role.busy = False
        role.proc = None
        role.current_run_id = None
        for _ in range(5):
            mgr.reconcile_persisted_deliveries(conn)
            if not run_delivery.queued_for_role(conn, "dev"):
                break

        assert delivered == [first["id"]]
        row = run_delivery.get(conn, waiting["id"])
        assert row["status"] == "dropped"
        assert row["dropped_reason"] == "run_became_non_dispatchable"
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (waiting["id"],)).fetchone()[0] == (
                "suspended")
    finally:
        conn.close()
