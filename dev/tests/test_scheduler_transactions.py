"""调度 tick 的 phase 事务边界与备份线程（v1.70 P1-2 / #152）。

验收：
- 每个 phase 结束提交或回滚，tick 不跨 phase 持有长写事务；
- 某个 phase 失败只回滚该 phase，后续 phase 继续并提交；
- 每日备份在独立线程执行，调度 tick 不被备份 I/O 阻塞。
"""
from __future__ import annotations

import threading
import time

from anvil import config
from anvil.db import open_conn
from anvil.scheduler import Scheduler

from tests.graph.conftest import make_env

_NOW = "2026-01-01T00:00:00"


def _insert_setting(conn, key: str, value: str = "1") -> None:
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
        (key, value, _NOW))


def _setting(conn, key: str):
    row = conn.execute(
        "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return None if row is None else row["value"]


def _read_setting(db_path: str, key: str):
    """用独立连接读取，确认写入已真实提交（而非停留在调度连接的事务里）。"""
    conn = open_conn(db_path)
    try:
        return _setting(conn, key)
    finally:
        conn.close()


def test_each_phase_commits_before_next_phase_runs(tmp_path, monkeypatch):
    """前一 phase 的写入在下一 phase 开始时已提交，且不占着写锁。"""
    env = make_env(tmp_path, monkeypatch)
    observed: dict[str, object] = {}

    def writer(conn):
        # 故意不提交：事务边界应由调度器在 phase 结束时收口。
        _insert_setting(conn, "phase.a")

    def observer(conn):
        observed["visible"] = _read_setting(env["db_path"], "phase.a")
        # 若上一 phase 仍持有写事务，这里的 API/daemon 侧写会等锁超时失败。
        other = open_conn(env["db_path"])
        try:
            other.execute("PRAGMA busy_timeout=200")
            _insert_setting(other, "api.write")
            other.commit()
            observed["api_wrote"] = True
        finally:
            other.close()

    sched = Scheduler(env["db_path"], env["orch"])
    sched._phase_domains = lambda conn: (
        ("custom", (
            ("writer", lambda: writer(conn)),
            ("observer", lambda: observer(conn)),
        )),
    )

    sched.tick_once()

    assert observed["visible"] == "1"
    assert observed.get("api_wrote") is True
    assert _read_setting(env["db_path"], "api.write") == "1"


def test_failed_phase_rolls_back_partial_write_and_later_phase_still_commits(
        tmp_path, monkeypatch):
    """失败 phase 的部分写入回滚，后续 phase 仍执行并提交（失败隔离不变）。"""
    env = make_env(tmp_path, monkeypatch)

    def failing(conn):
        _insert_setting(conn, "phase.boom")
        raise RuntimeError("boom")

    def later(conn):
        _insert_setting(conn, "phase.ok")

    sched = Scheduler(env["db_path"], env["orch"])
    sched._phase_domains = lambda conn: (
        ("custom", (
            ("failing", lambda: failing(conn)),
            ("later", lambda: later(conn)),
        )),
    )

    sched.tick_once()

    assert _read_setting(env["db_path"], "phase.boom") is None
    assert _read_setting(env["db_path"], "phase.ok") == "1"
    # 失败隔离：两个 phase 都跑过并记录了耗时。
    assert "custom.failing" in sched.last_phase_timings_ms
    assert "custom.later" in sched.last_phase_timings_ms


def test_backup_runs_on_dedicated_thread(tmp_path, monkeypatch):
    """每日备份由独立线程执行，而非调度线程。"""
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "BACKUP_ENABLED", True)
    sched = Scheduler(env["db_path"], env["orch"])

    done = threading.Event()
    seen: list[str] = []

    def record_thread():
        seen.append(threading.current_thread().name)
        done.set()

    monkeypatch.setattr(sched, "_backup_daily", record_thread)
    sched._start_backup_thread()
    try:
        assert done.wait(2), "备份线程应已开始执行备份"
        assert seen == ["anvil-backup"]
        assert seen[0] != threading.current_thread().name
    finally:
        sched.stop()


def test_tick_is_not_blocked_by_daily_backup(tmp_path, monkeypatch):
    """备份阻塞时 tick 仍能完成，调度不被备份 I/O 拖住。"""
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "BACKUP_ENABLED", True)
    sched = Scheduler(env["db_path"], env["orch"])
    sched._phase_domains = lambda conn: ()

    started = threading.Event()
    release = threading.Event()

    def slow_backup():
        started.set()
        release.wait(5)

    monkeypatch.setattr(sched, "_backup_daily", slow_backup)
    sched._start_backup_thread()
    try:
        assert started.wait(2), "备份线程应已开始"
        tick_started = time.monotonic()
        sched.tick_once()
        elapsed = time.monotonic() - tick_started
        assert elapsed < 1.0, f"tick 被备份阻塞了 {elapsed:.2f}s"
        assert not release.is_set(), "tick 不应等待备份结束"
    finally:
        release.set()
        sched.stop()


# ---------------------------------------------------------------------------
# #470: phase/commit failure keeps the dirty marker and retries next tick
# ---------------------------------------------------------------------------

def _count_setting(db_path: str, key: str) -> int:
    value = _read_setting(db_path, key)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def test_failed_slow_phase_preserves_dirty_and_retries_next_tick(
        tmp_path, monkeypatch):
    from anvil import scheduler_dirty

    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_SLOW_PHASE_INTERVAL", 15.0)
    key = "reconcile.human_todo_sync"
    calls = {"n": 0}

    def phase(conn):
        calls["n"] += 1
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at", ("phase.attempts", str(calls["n"]), _NOW))
        if calls["n"] == 2:
            raise RuntimeError("transient phase failure")

    sched = Scheduler(env["db_path"], env["orch"])
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]
    sched._phase_domains = lambda conn: (
        ("reconcile", (("human_todo_sync", lambda: phase(conn)),)),
    )

    sched.tick_once()  # baseline success at t=0
    assert _read_setting(env["db_path"], "phase.attempts") == "1"
    assert sched._phase_last_run[key] == 0.0

    # A business write marks the slow phase dirty inside the cadence window.
    conn = open_conn(env["db_path"])
    try:
        scheduler_dirty.mark(conn, key)
        conn.commit()
    finally:
        conn.close()

    clock["t"] = 5.0
    sched.tick_once()
    # The failed phase rolled back its partial write, did not advance the run
    # marker, and kept the dirty flag for the next tick.
    assert _read_setting(env["db_path"], "phase.attempts") == "1"
    assert sched._phase_last_run[key] == 0.0
    assert key in sched._dirty_phases
    assert sched.last_tick_metrics["phase_failures"] == 1

    clock["t"] = 10.0  # still inside the 15s cadence window
    sched.tick_once()
    # Dirty marker survived: the phase runs again and commits this time.
    assert _read_setting(env["db_path"], "phase.attempts") == "3"
    assert key in sched.last_phase_timings_ms
    assert key in sched.last_tick_metrics["dirty_phases"]
    assert key not in sched._dirty_phases
    assert sched._phase_last_run[key] == 10.0


def test_commit_failure_rolls_back_and_retries_dirty_phase_next_tick(
        tmp_path, monkeypatch):
    import anvil.scheduler as scheduler_module
    from tests.runtime_model.faults import FaultInjector

    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_SLOW_PHASE_INTERVAL", 15.0)
    faults = FaultInjector()
    faults.fail_commit(times=1)
    real_open = scheduler_module.open_conn

    def faulty_open(path, *, pooled=False):
        return faults.wrap(real_open(path, pooled=pooled))

    monkeypatch.setattr(scheduler_module, "open_conn", faulty_open)
    key = "reconcile.human_todo_sync"

    def phase(conn):
        _insert_setting(conn, "phase.commit")

    sched = Scheduler(env["db_path"], env["orch"])
    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]
    sched._phase_domains = lambda conn: (
        ("reconcile", (("human_todo_sync", lambda: phase(conn)),)),
    )

    sched.tick_once()
    assert faults.fired == 1
    assert _read_setting(env["db_path"], "phase.commit") is None
    assert sched.last_tick_metrics["phase_failures"] == 1
    assert key in sched._dirty_phases
    assert key not in sched._phase_last_run

    clock["t"] = 5.0
    sched.tick_once()
    assert _read_setting(env["db_path"], "phase.commit") == "1"
    assert sched.last_tick_metrics["phase_failures"] == 0
    assert key in sched.last_phase_timings_ms
    assert key not in sched._dirty_phases
