"""Ticket #486: Unit-of-Work transaction boundary and error mapping."""
from __future__ import annotations

import sqlite3

import pytest

from anvil.services.use_cases.errors import Conflict, Unavailable, UseCaseError
from anvil.services.use_cases.unit_of_work import UnitOfWork


def _conn(tmp_path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / "uow.db"))
    conn.execute("CREATE TABLE items (id TEXT PRIMARY KEY)")
    conn.commit()
    return conn


def test_transaction_commits_on_success(tmp_path):
    conn = _conn(tmp_path)
    with UnitOfWork(conn).transaction():
        conn.execute("INSERT INTO items (id) VALUES ('a')")
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    conn.close()


def test_transaction_rolls_back_use_case_error(tmp_path):
    conn = _conn(tmp_path)
    with pytest.raises(Conflict):
        with UnitOfWork(conn).transaction():
            conn.execute("INSERT INTO items (id) VALUES ('b')")
            raise Conflict("stale state")
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    conn.close()


def test_integrity_error_translates_to_conflict_with_actionable_envelope(
        tmp_path):
    conn = _conn(tmp_path)
    conn.execute("INSERT INTO items (id) VALUES ('dup')")
    conn.commit()
    with pytest.raises(Conflict) as excinfo:
        with UnitOfWork(conn).transaction():
            conn.execute("INSERT INTO items (id) VALUES ('dup')")
    error = excinfo.value
    assert error.status_code == 409
    assert error.code == "conflict"
    assert error.action
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    conn.close()


def test_busy_operational_error_translates_to_retryable_unavailable():
    class BusyConn:
        in_transaction = False

        def execute(self, *_args, **_kwargs):
            raise sqlite3.OperationalError("database is locked")

        def rollback(self):
            pass

        def commit(self):
            pass

    with pytest.raises(Unavailable) as excinfo:
        with UnitOfWork(BusyConn()).transaction():
            BusyConn().execute("INSERT")
    error = excinfo.value
    assert error.status_code == 503
    assert error.code == "service_unavailable"
    assert error.headers.get("Retry-After") == "1"


def test_nested_transaction_commits_at_outer_boundary(tmp_path):
    conn = _conn(tmp_path)
    uow = UnitOfWork(conn)
    with uow.transaction():
        with uow.transaction():
            conn.execute("INSERT INTO items (id) VALUES ('nested')")
        # inner transaction did not commit on its own
        assert conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    conn.close()


def test_base_error_defaults_are_machine_readable():
    error = UseCaseError("boom")
    assert error.status_code >= 400
    assert error.code
    assert error.message == "boom"
