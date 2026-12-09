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
