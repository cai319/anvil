"""#446: SQLite connection pool, memory bounds and connection lifecycle.

Deterministic tests for the connection module (no wall-clock or machine
specific assertions):

- default request connections use a small bounded page cache and disable mmap;
- the old large-cache/mmap behaviour stays reachable through environment
  variables (rollback);
- closed connections return to the process-owned bounded pool and are reused;
- pool size bounds concurrent connections and waiters are observable;
- close/rollback, FK/busy_timeout, slow-SQL tracer and in-memory behaviour are
  preserved.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

import pytest

from anvil import config, db
from anvil.db import PoolTimeoutError


def _pragma(conn: sqlite3.Connection, name: str):
    return conn.execute(f"PRAGMA {name}").fetchone()[0]


def _closed_pool() -> None:
    """Drop idle pooled connections so each test observes a clean process pool."""
    db.close_pool()


@pytest.fixture(autouse=True)
def _clean_pool_env(monkeypatch):
    for name in ("ANVIL_SQLITE_CACHE_SIZE", "ANVIL_SQLITE_MMAP_SIZE",
                 "ANVIL_DB_POOL", "ANVIL_DB_POOL_SIZE",
                 "ANVIL_DB_POOL_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    db.close_pool()
    yield
    db.close_pool()


def test_default_request_connection_uses_small_cache_and_no_mmap(
        tmp_path, monkeypatch):
    monkeypatch.delenv("ANVIL_SQLITE_CACHE_SIZE", raising=False)
    monkeypatch.delenv("ANVIL_SQLITE_MMAP_SIZE", raising=False)
    _closed_pool()
    path = str(tmp_path / "small.db")
    db.connect(path).close()

    assert config.SQLITE_CACHE_SIZE < 0
    assert abs(config.SQLITE_CACHE_SIZE) <= 4096  # <= 4 MiB per connection
    assert 0 <= config.SQLITE_MMAP_SIZE <= 16 * 1024 * 1024

    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "cache_size") == config.SQLITE_CACHE_SIZE
        assert _pragma(conn, "mmap_size") == config.SQLITE_MMAP_SIZE
    finally:
        conn.close()


def test_pragma_env_rollback_restores_previous_large_cache_and_mmap(
        tmp_path, monkeypatch):
    path = str(tmp_path / "rollback.db")
    db.connect(path).close()
    monkeypatch.setenv("ANVIL_SQLITE_CACHE_SIZE", "-20000")
    monkeypatch.setenv("ANVIL_SQLITE_MMAP_SIZE", str(256 * 1024 * 1024))

    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "cache_size") == -20000
        assert _pragma(conn, "mmap_size") == 256 * 1024 * 1024
    finally:
        conn.close()

    # Resolved settings reflect the rollback for the metrics surface too.
    stats = db.pool_stats()
    assert stats["cache_size"] == -20000
    assert stats["mmap_size_bytes"] == 256 * 1024 * 1024

    # Removing the env overrides returns the next lease to the small defaults.
    monkeypatch.delenv("ANVIL_SQLITE_CACHE_SIZE")
    monkeypatch.delenv("ANVIL_SQLITE_MMAP_SIZE")
    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "cache_size") == config.SQLITE_CACHE_SIZE
        assert _pragma(conn, "mmap_size") == config.SQLITE_MMAP_SIZE
    finally:
        conn.close()


def test_closed_connection_returns_to_pool_and_is_reused(tmp_path):
    path = str(tmp_path / "reuse.db")
    db.connect(path).close()

    first = db.open_conn(path)
    first._test_marker = "lease-1"
    first.close()
    stats = db.pool_stats()
    assert stats["open"] == 1
    assert stats["active"] == 0
    assert stats["idle"] == 1

    second = db.open_conn(path)
    try:
        assert second is first
        assert getattr(second, "_test_marker", None) == "lease-1"
        assert db.pool_stats()["active"] == 1
        assert db.pool_stats()["acquired_total"] >= 2
    finally:
        second.close()
    assert db.pool_stats()["active"] == 0


def test_pool_bounds_connections_and_counts_waiters(
        tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_DB_POOL_SIZE", "2")
    monkeypatch.setenv("ANVIL_DB_POOL_TIMEOUT_SECONDS", "2")
    path = str(tmp_path / "bounded.db")
    db.connect(path).close()

    held = [db.open_conn(path), db.open_conn(path)]
    stats = db.pool_stats()
    assert stats["limit"] == 2
    assert stats["open"] == 2
    assert stats["active"] == 2
    assert stats["peak_active"] == 2

    acquired = threading.Event()
    errors: list[BaseException] = []

    def worker():
        try:
            conn = db.open_conn(path)
            acquired.set()
            conn.close()
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if db.pool_stats()["waiters"] >= 1:
            break
        time.sleep(0.005)
    stats = db.pool_stats()
    assert stats["waiters"] == 1
    assert stats["wait_count"] >= 1
    assert stats["open"] <= 2
    assert stats["active"] <= 2

    held.pop().close()
    thread.join(timeout=2.0)
    assert acquired.is_set()
    assert errors == []
    final = db.pool_stats()
    assert final["active"] == 1
    assert final["open"] <= 2
    assert final["peak_active"] <= 2
    assert final["waiters"] == 0
    held[0].close()


def test_pool_times_out_when_all_leases_are_held(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_DB_POOL_SIZE", "1")
    monkeypatch.setenv("ANVIL_DB_POOL_TIMEOUT_SECONDS", "0.1")
    path = str(tmp_path / "timeout.db")
    db.connect(path).close()

    held = db.open_conn(path)
    try:
        started = time.monotonic()
        with pytest.raises(PoolTimeoutError):
            db.open_conn(path)
        elapsed = time.monotonic() - started
        assert elapsed >= 0.05
        stats = db.pool_stats()
        assert stats["waiters"] == 0
        assert stats["wait_count"] >= 1
        assert stats["active"] == 1
    finally:
        held.close()


def test_pool_release_rolls_back_uncommitted_transaction(tmp_path):
    path = str(tmp_path / "rollback-write.db")
    db.connect(path).close()
    conn = db.open_conn(path)
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    conn.execute("INSERT INTO items (id, name) VALUES (1, 'draft')")
    assert conn.in_transaction
    conn.close()

    again = db.open_conn(path)
    try:
        assert again is conn
        assert again.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
        again.execute("INSERT INTO items (id, name) VALUES (2, 'committed')")
        again.commit()
    finally:
        again.close()

    final = db.open_conn(path)
    try:
        rows = final.execute("SELECT id, name FROM items").fetchall()
        assert [(row["id"], row["name"]) for row in rows] == [(2, "committed")]
    finally:
        final.close()


def test_concurrent_leases_are_distinct_connections_and_isolated(tmp_path):
    path = str(tmp_path / "isolation.db")
    db.connect(path).close()
    one = db.open_conn(path)
    two = db.open_conn(path)
    try:
        assert one is not two
        one.execute("CREATE TABLE lease_isolation_t (id INTEGER PRIMARY KEY, body TEXT)")
        one.commit()
        one.execute("INSERT INTO lease_isolation_t (id, body) VALUES (1, 'pending')")
        # Uncommitted write is not visible to the other lease.
        assert two.execute(
            "SELECT COUNT(*) FROM lease_isolation_t").fetchone()[0] == 0
        one.commit()
        assert two.execute(
            "SELECT COUNT(*) FROM lease_isolation_t").fetchone()[0] == 1
    finally:
        one.close()
        two.close()
    assert db.pool_stats()["active"] == 0


def test_pool_resets_connection_state_between_leases(tmp_path):
    path = str(tmp_path / "reset.db")
    db.connect(path).close()
    conn = db.open_conn(path)
    base_isolation = conn.isolation_level
    conn.row_factory = None
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys=OFF;")
    conn.close()

    again = db.open_conn(path)
    try:
        assert again is conn
        assert again.row_factory is sqlite3.Row
        assert again.isolation_level == base_isolation
        assert _pragma(again, "foreign_keys") == 1
        assert _pragma(again, "busy_timeout") == 5000
    finally:
        again.close()


def test_pooled_connection_preserves_fk_busy_timeout_and_slow_sql_tracer(
        tmp_path, monkeypatch, caplog):
    import logging

    path = str(tmp_path / "pragmas.db")
    db.connect(path).close()

    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "foreign_keys") == 1
        assert _pragma(conn, "busy_timeout") == 5000
    finally:
        conn.close()

    monkeypatch.setattr(config, "SLOW_SQL_MS", 1e-9)
    conn = db.open_conn(path)
    try:
        with caplog.at_level(logging.WARNING, logger="anvil.db"):
            conn.execute("SELECT 1").fetchall()
            conn.execute("SELECT 2").fetchall()
        assert [r for r in caplog.records if "slow SQL" in r.getMessage()]
    finally:
        conn.close()

    monkeypatch.setattr(config, "SLOW_SQL_MS", 0.0)
    caplog.clear()
    conn = db.open_conn(path)
    try:
        with caplog.at_level(logging.WARNING, logger="anvil.db"):
            conn.execute("SELECT 1").fetchall()
            conn.execute("SELECT 2").fetchall()
        assert not [r for r in caplog.records if "slow SQL" in r.getMessage()]
    finally:
        conn.close()


def test_in_memory_connections_are_isolated_and_not_pooled():
    db.close_pool()
    one = db.open_conn(":memory:")
    try:
        one.execute("CREATE TABLE only_here (id INTEGER)")
        one.commit()
        two = db.open_conn(":memory:")
        try:
            assert two is not one
            tables = {
                row["name"] for row in two.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert "only_here" not in tables
        finally:
            two.close()
        stats = db.pool_stats()
        assert stats["open"] == 0
        assert stats["active"] == 0
    finally:
        one.close()


def test_global_pool_limit_evicts_idle_connections_from_other_paths(
        tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_DB_POOL_SIZE", "2")
    path_a = str(tmp_path / "a.db")
    path_b = str(tmp_path / "b.db")
    db.connect(path_a).close()
    db.connect(path_b).close()

    a1 = db.open_conn(path_a)
    a2 = db.open_conn(path_a)
    a1.close()
    a2.close()
    assert db.pool_stats()["open"] == 2
    assert db.pool_stats()["idle"] == 2

    b = db.open_conn(path_b)
    try:
        stats = db.pool_stats()
        assert stats["open"] <= 2
        assert stats["active"] == 1
        assert stats["idle"] == 1
        assert stats["evicted_for_capacity"] >= 1
    finally:
        b.close()


def test_pool_can_be_disabled_for_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_DB_POOL", "0")
    path = str(tmp_path / "unpooled.db")
    db.connect(path).close()
    conn = db.open_conn(path)
    conn.close()
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
    stats = db.pool_stats()
    assert stats["enabled"] is False
    assert stats["open"] == 0


def test_replaced_database_file_is_not_served_from_a_stale_pooled_connection(
        tmp_path):
    path = tmp_path / "replace.db"
    # Build a plain (non-WAL) database so replacing the file in place does not
    # leave sidecar files from a still-idle pooled connection.
    raw = sqlite3.connect(str(path))
    try:
        raw.execute("CREATE TABLE old_table (id INTEGER)")
        raw.commit()
    finally:
        raw.close()
    conn = db.open_conn(str(path))
    conn.close()
    assert db.pool_stats()["idle"] == 1

    replacement = tmp_path / "replacement.db"
    raw = sqlite3.connect(str(replacement))
    try:
        raw.execute("CREATE TABLE new_table (id INTEGER)")
        raw.commit()
    finally:
        raw.close()
    os.replace(replacement, path)

    fresh = db.open_conn(str(path))
    try:
        tables = {
            row["name"] for row in fresh.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "new_table" in tables
        assert "old_table" not in tables
    finally:
        fresh.close()


def test_full_close_pool_resets_cumulative_stats_for_isolated_bounds(
        tmp_path, monkeypatch):
    """A full close_pool() must leave a clean process pool for later tests.

    Cumulative diagnostics (peak_active, acquired_total, ...) used to persist
    across tests in one process, so a bounded-pool test running after unrelated
    earlier activity observed a stale peak above its configured limit.
    """
    path = str(tmp_path / "prior.db")
    db.connect(path).close()
    prior = [db.open_conn(path) for _ in range(3)]
    for conn in prior:
        conn.close()
    before = db.pool_stats()
    assert before["peak_active"] >= 3
    assert before["acquired_total"] >= 3
    assert before["idle"] == 3

    db.close_pool()  # full close: drop idle handles and reset cumulative stats
    after = db.pool_stats()
    assert after["open"] == 0
    assert after["active"] == 0
    assert after["idle"] == 0
    assert after["peak_active"] == 0
    assert after["acquired_total"] == 0
    assert after["wait_count"] == 0

    monkeypatch.setenv("ANVIL_DB_POOL_SIZE", "2")
    bounded = str(tmp_path / "bounded.db")
    db.connect(bounded).close()
    held = [db.open_conn(bounded), db.open_conn(bounded)]
    try:
        stats = db.pool_stats()
        assert stats["limit"] == 2
        assert stats["active"] == 2
        assert stats["peak_active"] == 2
        assert stats["acquired_total"] == 2
    finally:
        for conn in held:
            conn.close()
    assert db.pool_stats()["peak_active"] == 2


def test_pool_reports_lease_age_and_holder_diagnostics_on_timeout(
        tmp_path, monkeypatch):
    monkeypatch.setenv("ANVIL_DB_POOL_SIZE", "1")
    monkeypatch.setenv("ANVIL_DB_POOL_TIMEOUT_SECONDS", "0.05")
    path = str(tmp_path / "holders.db")
    db.connect(path).close()

    held = db.open_conn(path)
    try:
        time.sleep(0.01)
        live = db.pool_stats()
        assert live["in_use"] == 1
        assert live["active"] == 1
        assert live["oldest_lease_ms"] > 0
        with pytest.raises(PoolTimeoutError) as excinfo:
            db.open_conn(path)
        message = str(excinfo.value)
        assert "holders:" in message
        assert "held" in message
    finally:
        held.close()
    after = db.pool_stats()
    assert after["in_use"] == 0
    assert after["oldest_lease_ms"] == 0
    assert after["longest_hold_ms"] > 0


@pytest.mark.asyncio
async def test_pool_timeout_returns_503_with_retry_after(
        client, app, monkeypatch):
    from tests.conftest import API, human_headers

    monkeypatch.setenv("ANVIL_DB_POOL_SIZE", "1")
    monkeypatch.setenv("ANVIL_DB_POOL_TIMEOUT_SECONDS", "0.05")
    db.close_pool()
    held = db.open_conn(app.state.db_path)
    try:
        response = await client.get(f"{API}/me", headers=human_headers())
        assert response.status_code == 503, response.text
        assert response.headers.get("retry-after") == "1"
        assert "timed out" in response.json()["detail"]
    finally:
        held.close()
