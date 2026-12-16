"""#444: persistent run delivery queue state and scheduler/daemon delivery seams."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import run_delivery
from anvil.services import runs as runs_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


def _conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    conn = connect(str(tmp_path / "queue.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,enabled,created_at,updated_at) "
        "VALUES ('dev','Dev',?,'{}',1,?,?)", (str(data / "agents" / "dev"), now, now))
    conn.commit()
    return conn


def test_enqueue_creates_persistent_metadata_and_coalesces_same_run(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        run = runs_service.create_run(conn, "dev", "T1", prompt="work")
        first = run_delivery.enqueue(conn, run["id"], priority=50, now="2026-01-01T00:00:00+00:00")
        assert first["run_id"] == run["id"]
        assert first["role_slug"] == "dev"
        assert first["task_id"] == "T1"
        assert first["priority"] == 50
        assert first["status"] == "queued"
        assert first["enqueued_at"] == "2026-01-01T00:00:00+00:00"
        assert first["attempts"] == 0
        assert first["next_delivery_at"] == "2026-01-01T00:00:00+00:00"

        second = run_delivery.enqueue(
            conn, run["id"], priority=10, now="2026-01-01T00:00:05+00:00")
        assert second["id"] == first["id"]
        assert second["priority"] == 10
        # Coalescing keeps the original wait start (aging is not reset).
        assert second["enqueued_at"] == "2026-01-01T00:00:00+00:00"
        assert len(run_delivery.queued_for_role(conn, "dev")) == 1
        assert run_delivery.is_queued(conn, run["id"]) is True
    finally:
        conn.close()


def test_delivery_attempts_and_terminal_release_allow_redelivery(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        run = runs_service.create_run(conn, "dev", "T1", prompt="work")
        run_delivery.enqueue(conn, run["id"], priority=20)
        assert run_delivery.mark_delivering(conn, run["id"], now="2026-01-01T00:00:01+00:00")
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "delivering"
        assert row["attempts"] == 1
        assert run_delivery.mark_delivered(conn, run["id"], now="2026-01-01T00:00:02+00:00")
        assert run_delivery.is_queued(conn, run["id"]) is False
        done = run_delivery.get(conn, run["id"])
        assert done["status"] == "delivered"
        assert done["delivered_at"] == "2026-01-01T00:00:02+00:00"

        # The same run can be resumed/woken again later as a new delivery.
        again = run_delivery.enqueue(conn, run["id"], priority=20)
        assert again["id"] != done["id"]
        assert again["status"] == "queued"
        assert run_delivery.mark_dropped(
            conn, run["id"], "run_became_non_dispatchable")
        dropped = run_delivery.get(conn, run["id"])
        assert dropped["status"] == "dropped"
        assert dropped["dropped_reason"] == "run_became_non_dispatchable"
    finally:
        conn.close()


def test_queued_rows_are_scoped_and_sorted_by_priority_then_enqueued_at(tmp_path, monkeypatch):
    conn = _conn(tmp_path, monkeypatch)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T2','t2','in_progress',?,?)", (now, now))
        conn.commit()
        r1 = runs_service.create_run(conn, "dev", "T1", prompt="a")
        r2 = runs_service.create_run(conn, "dev", "T2", prompt="b")
        r3 = runs_service.create_run(conn, "dev", "T1", prompt="c")
        run_delivery.enqueue(conn, r1["id"], priority=50, now="2026-01-01T00:00:00+00:00")
        run_delivery.enqueue(conn, r2["id"], priority=20, now="2026-01-01T00:00:02+00:00")
        run_delivery.enqueue(conn, r3["id"], priority=20, now="2026-01-01T00:00:01+00:00")
        ordered = [r["run_id"] for r in run_delivery.queued_for_role(conn, "dev")]
        assert ordered == [r3["id"], r2["id"], r1["id"]]
        assert [r["run_id"] for r in run_delivery.queued_for_task(conn, "T1")] == [
            r3["id"], r1["id"]]

        # Cancelling/dropping a task removes only its active queue rows.
        assert run_delivery.drop_for_task(conn, "T1", "task_cancelled") == 2
        assert [r["run_id"] for r in run_delivery.queued_for_role(conn, "dev")] == [
            r2["id"]]
    finally:
        conn.close()


def test_queue_table_is_additive_idempotent_migration(tmp_path):
    path = str(tmp_path / "migrate.db")
    conn = connect(path)
    try:
        conn.execute("DROP TABLE run_deliveries")
        conn.execute("DELETE FROM settings WHERE key='schema.run_deliveries_v1'")
        conn.commit()
    finally:
        conn.close()
    conn = connect(path)
    try:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(run_deliveries)")}
        assert {
            "run_id", "role_slug", "task_id", "slice_key", "slice_id",
            "stage", "priority", "status", "enqueued_at", "attempts",
            "next_delivery_at", "claimed_at", "delivered_at",
            "dropped_reason", "updated_at",
        } <= cols
        assert conn.execute(
            "SELECT value FROM settings WHERE key='schema.run_deliveries_v1'"
        ).fetchone()["value"] == "1"
    finally:
        conn.close()


def test_queue_scope_matcher_is_shared_between_items_and_persisted_rows():
    from types import SimpleNamespace
    from anvil.services.daemon_common import context_key
    from anvil.services.run_delivery import queue_scope_matches

    row = {"task_id": "T1", "slice_key": "C1", "slice_id": "S1",
           "stage": "verify"}
    item = SimpleNamespace(task_id="T1", slice_key="C1", slice_id="S1",
                           stage="verify")
    key = context_key("T1", "C1", slice_id="S1", stage="verify")
    for candidate in (row, item):
        assert queue_scope_matches(candidate, task_id="T1", key=key)
        assert not queue_scope_matches(candidate, task_id="T2", key=key)
        assert queue_scope_matches(
            candidate, task_id="T1", stage="verify", slice_id="S1")
        assert not queue_scope_matches(
            candidate, task_id="T1", stage="verify", slice_id="S2")
        assert queue_scope_matches(candidate, task_id="T1", all_slices=True)
    old_row = {"task_id": "T1", "slice_key": "C2", "slice_id": "S2",
               "stage": "verify"}
    assert not queue_scope_matches(
        old_row, task_id="T1", key=context_key("T1", "C1",
                                               slice_id="S1", stage="verify"))
    assert queue_scope_matches(
        old_row, task_id="T1", key=context_key("T1", "C2",
                                               slice_id="S2", stage="verify"))
    assert queue_scope_matches(old_row, task_id="T1", all_slices=True)
