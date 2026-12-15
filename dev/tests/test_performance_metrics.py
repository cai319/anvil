"""#455: deterministic system performance metrics and delivery retry readings."""
from __future__ import annotations

import asyncio

import pytest

from anvil import config, perf_metrics
from anvil import shutdown as shutdown_service
from anvil.api import events
from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import daemon as daemon_service
from anvil.services import run_delivery
from anvil.services.daemon import DaemonManager
from tests.graph.conftest import make_env, seed_task_run
from tests.graph.test_run_delivery_flow import _busy_role, _setup

pytest.importorskip("anvil.graph")


@pytest.fixture(autouse=True)
def _reset_metrics():
    perf_metrics.reset_scheduler_stats()
    perf_metrics.reset_delivery_queue_stats()
    yield
    perf_metrics.reset_scheduler_stats()
    perf_metrics.reset_delivery_queue_stats()


def test_scheduler_tick_updates_system_metrics_with_timings_and_run_skip_counts(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_SLOW_PHASE_INTERVAL", 15.0)
    sched = Scheduler(env["db_path"], env["orch"])
    sched._phase_domains = lambda conn: (
        ("reconcile", (
            ("human_todo_sync", lambda: sched._human_todo_sync(conn)),
        )),
    )
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]

    sched.tick_once()
    snap = perf_metrics.snapshot()["scheduler"]
    key = "reconcile.human_todo_sync"
    assert snap["enabled"] is True
    assert snap["ticks_total"] == 1
    assert snap["last_tick_at"]
    assert snap["last_tick_ms"] == sched.last_tick_ms
    assert snap["total_ms"] == sched.last_tick_ms
    assert key in snap["phase_timings_ms"]
    assert snap["phase_timings_ms"] == snap["last_phase_timings_ms"]
    assert snap["phases_run"] == 1
    assert snap["phases_skipped"] == 0
    assert snap["slow_phases"] == [key]
    assert snap["skipped_phases"] == []
    assert snap["dirty_phases"] == []
    assert snap["changed"] == sched.last_tick_changed
    assert snap["metrics"]["phases_run"] == 1
    assert snap["metrics"]["slow_phases"] == [key]

    clock["t"] = 5.0
    sched.tick_once()
    skipped = perf_metrics.snapshot()["scheduler"]
    assert skipped["ticks_total"] == 2
    assert skipped["phase_timings_ms"] == {}
    assert skipped["phases_run"] == 0
    assert skipped["phases_skipped"] == 1
    assert skipped["skipped_phases"] == [key]
    assert skipped["slow_phases"] == []


async def test_system_metrics_sse_section_tracks_live_bus_counters():
    events.publish("perf.test", {"n": 0})
    before = events.stats()
    sub = events.subscribe(maxsize=4)
    try:
        for _ in range(3):
            events.publish("tick", {})
        for index in range(10):
            events.publish("task", {"id": f"T-{index}"})
        await asyncio.sleep(0)
        live = events.stats()
        snap = perf_metrics.snapshot()["sse"]
        assert snap["mode"] == live["mode"]
        assert snap["subscribers"] >= 1
        assert snap["subscribers"] == live["subscribers"]
        assert snap["queue_depth"] == live["queue_depth"] <= 4
        assert snap["capacity"] == live["capacity"]
        assert snap["dropped"] == live["dropped"] >= before["dropped"] + 6
        assert snap["coalesced"] == live["coalesced"] >= before["coalesced"] + 2
        assert snap["published"] == live["published"] >= before["published"] + 13
    finally:
        sub.close()


def test_system_metrics_reports_database_and_graph_sizes_and_wal(
        tmp_path, monkeypatch):
    db_path = tmp_path / "anvil.db"
    db_path.write_bytes(b"a" * 1000)
    (tmp_path / "anvil.db-wal").write_bytes(b"b" * 250)
    (tmp_path / "anvil.db-shm").write_bytes(b"c" * 50)
    graph_path = tmp_path / "anvil-graph.db"
    graph_path.write_bytes(b"g" * 700)
    (tmp_path / "anvil-graph.db-wal").write_bytes(b"w" * 120)
    monkeypatch.setattr(config, "SQLITE_PATH", db_path)
    monkeypatch.setattr(config, "GRAPH_DB_PATH", graph_path)

    snap = perf_metrics.snapshot()
    database = snap["database"]
    assert database["path"] == str(db_path)
    assert database["exists"] is True
    assert database["size_bytes"] == 1000
    assert database["wal_bytes"] == 250
    assert database["shm_bytes"] == 50
    assert database["total_bytes"] == 1300
    assert database["size_mib"] == round(1000 / (1024 * 1024), 3)
    graph = snap["graph_database"]
    assert graph["path"] == str(graph_path)
    assert graph["exists"] is True
    assert graph["size_bytes"] == 700
    assert graph["wal_bytes"] == 120
    assert graph["total_bytes"] == 820
    assert snap["db_size_bytes"] == 1000
    assert snap["db_wal_bytes"] == 250
    assert snap["graph_db_size_bytes"] == 700
    assert snap["graph_db_wal_bytes"] == 120

    missing = perf_metrics.snapshot(
        db_path=str(tmp_path / "missing.db"),
        graph_db_path=str(tmp_path / "missing-graph.db"))
    assert missing["database"]["exists"] is False
    assert missing["database"]["size_bytes"] == 0
    assert missing["graph_database"]["exists"] is False
    assert missing["graph_database"]["wal_bytes"] == 0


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


def test_delivery_queue_metrics_count_retry_attempts(
        tmp_path, monkeypatch):
    original = daemon_service.get_manager()
    env = make_env(tmp_path, monkeypatch)
    mgr, _counters = _setup(env, monkeypatch)
    _busy_role(mgr)
    run = seed_task_run(env, "T-RETRY")
    conn = open_conn(env["db_path"])
    try:
        result = mgr.enqueue_run_delivery(conn, run["id"])
        assert result["queued"] is True
        # First claim was abandoned mid-delivery (process died before send).
        assert run_delivery.claim_delivering(conn, run["id"]) == 1
        assert run_delivery.get(conn, run["id"])["status"] == "delivering"
    finally:
        conn.close()

    mgr.shutdown()
    shutdown_service.reset_shutdown()
    perf_metrics.reset_delivery_queue_stats()
    mgr2 = DaemonManager(env["db_path"], enabled=False)
    daemon_service.bind_manager(mgr2)
    delivered: list[str] = []
    mgr2.on_resolve_delivery = lambda _conn, _rid: _Plan()
    mgr2.on_project = lambda *a, **k: None
    monkeypatch.setattr(
        mgr2, "_switch_context_locked",
        lambda _conn, _role, item: delivered.append(item.run_id) or True)
    conn = open_conn(env["db_path"])
    try:
        mgr2.reconcile_persisted_deliveries(conn)
        assert delivered == [run["id"]]
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "delivered"
        assert row["attempts"] == 2

        dq = perf_metrics.snapshot()["delivery_queue"]
        assert dq["attempts_total"] == 1
        assert dq["retries_total"] == 1
        assert dq["retries_by_role"]["dev"] == 1
        assert dq["last_retry"]["run_id"] == run["id"]
        assert dq["last_retry"]["task_id"] == "T-RETRY"
        assert dq["last_retry"]["attempt"] == 2
        assert dq["roles"]["dev"] == {
            "in_memory": 0,
            "persisted": 0,
            "max_depth": config.DELIVERY_QUEUE_MAX_DEPTH,
            "saturated": False,
        }
    finally:
        conn.close()
        try:
            mgr2.shutdown()
        finally:
            shutdown_service.reset_shutdown()
            daemon_service.bind_manager(original)
