"""慢 SQL 开关：默认关闭；开启后超阈值语句写 warning。"""
from __future__ import annotations

import logging
import sqlite3

from anvil import config, db


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def test_tracer_logs_statement_at_or_above_threshold(caplog):
    conn = _conn()
    ticks = iter([100.0, 100.001, 100.050])  # 安装、首语句、次语句
    assert db.install_slow_sql_tracer(
        conn, 10.0, clock=lambda: next(ticks)) is True

    with caplog.at_level(logging.WARNING, logger="anvil.db"):
        conn.execute("SELECT 1").fetchall()   # 1ms，不告警
        conn.execute("SELECT 2").fetchall()   # 上一语句 49ms，告警

    warnings = [r.getMessage() for r in caplog.records if "slow SQL" in r.getMessage()]
    assert len(warnings) == 1
    assert "SELECT 1" in warnings[0]
    assert "49.0ms" in warnings[0]


def test_tracer_disabled_for_non_positive_threshold():
    conn = _conn()
    assert db.install_slow_sql_tracer(conn, 0.0) is False
    assert db.install_slow_sql_tracer(conn, -5.0) is False


def test_raw_connect_installs_tracer_only_when_enabled(monkeypatch, caplog):
    monkeypatch.setattr(config, "SLOW_SQL_MS", 0.0)
    conn = db._raw_connect(":memory:")
    with caplog.at_level(logging.WARNING, logger="anvil.db"):
        conn.execute("SELECT 1").fetchall()
        conn.execute("SELECT 2").fetchall()
    conn.close()
    assert not [r for r in caplog.records if "slow SQL" in r.getMessage()]

    monkeypatch.setattr(config, "SLOW_SQL_MS", 1e-9)
    conn = db._raw_connect(":memory:")
    with caplog.at_level(logging.WARNING, logger="anvil.db"):
        conn.execute("SELECT 1").fetchall()
        conn.execute("SELECT 2").fetchall()
    conn.close()
    assert [r for r in caplog.records if "slow SQL" in r.getMessage()]
