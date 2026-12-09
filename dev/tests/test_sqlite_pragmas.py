"""v1.70 P1-1: SQLite connection pragmas (#151).

Acceptance:
- request connections use ``synchronous=NORMAL`` by default, configurable to FULL;
- ``journal_mode`` is set only during initialization, not on every connection;
- request connections also set ``cache_size`` / ``mmap_size``.

These tests assert the PRAGMA values observed by any caller of ``open_conn``
and that a plain (non-initialized) database is left in its existing journal
mode until ``connect`` runs.
"""
from __future__ import annotations

import sqlite3

from anvil import config, db


def _db_path(tmp_path) -> str:
    return str(tmp_path / "pragma.db")


def _pragma(conn: sqlite3.Connection, name: str):
    return conn.execute(f"PRAGMA {name}").fetchone()[0]


def test_open_conn_sets_request_scoped_pragmas(tmp_path, monkeypatch):
    monkeypatch.delenv("ANVIL_SQLITE_SYNC", raising=False)
    path = _db_path(tmp_path)
    db.connect(path).close()

    conn = db.open_conn(path)
    try:
        # 1 == NORMAL, 2 == FULL (SQLite synchronous levels).
        assert _pragma(conn, "synchronous") == 1
        assert _pragma(conn, "cache_size") == config.SQLITE_CACHE_SIZE
        assert _pragma(conn, "mmap_size") == config.SQLITE_MMAP_SIZE
    finally:
        conn.close()


def test_synchronous_is_configurable_back_to_full(tmp_path, monkeypatch):
    path = _db_path(tmp_path)
    db.connect(path).close()
    monkeypatch.setenv("ANVIL_SQLITE_SYNC", "FULL")

    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "synchronous") == 2
    finally:
        conn.close()


def test_invalid_synchronous_value_falls_back_to_normal(tmp_path, monkeypatch):
    path = _db_path(tmp_path)
    db.connect(path).close()
    monkeypatch.setenv("ANVIL_SQLITE_SYNC", "not-a-level")

    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "synchronous") == 1
    finally:
        conn.close()


def test_journal_mode_is_only_set_during_initialization(tmp_path):
    path = _db_path(tmp_path)
    # A database created outside anvil stays in SQLite's default journal mode.
    raw = sqlite3.connect(path)
    try:
        assert _pragma(raw, "journal_mode") == "delete"
    finally:
        raw.close()

    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "journal_mode") == "delete"
    finally:
        conn.close()

    # Initialization (create_app path) switches the database to WAL once.
    init = db.connect(path)
    try:
        assert _pragma(init, "journal_mode") == "wal"
    finally:
        init.close()

    conn = db.open_conn(path)
    try:
        assert _pragma(conn, "journal_mode") == "wal"
    finally:
        conn.close()
