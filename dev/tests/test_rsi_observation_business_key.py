"""Observation idempotency by business key (ticket #332 / v1.85.1).

An RSI observation is identified by ``(role, task, completion_key)``. Retries
and repeated closeout deliveries of the same completion must not create another
observation or inflate the read models. Content hashes stay indexes, never
identities.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import rsi
from anvil.services import tasks as tasks_service
from anvil.util import now_iso


@pytest.fixture(autouse=True)
def _rsi_enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)


def _role(conn, slug: str) -> None:
    conn.execute(
        "INSERT INTO roles (slug, display_name, home_path, definition_json, "
        "created_at, updated_at, enabled) VALUES (?,?,?,?,?,?,1)",
        (slug, slug, f"/tmp/{slug}",
         '{"rsi": {"enabled": true}}', now_iso(), now_iso()))


def _task(conn, task_id: str) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, type, status, assignee, planner, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (task_id, "RSI 观测", "feature", "done", "role-a", None,
         now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) VALUES (?,?,?)",
        (task_id, "role-a", now_iso()))


def _seed(conn, task_id: str = "T-RSI") -> None:
    for slug in ("role-a", "role-b"):
        _role(conn, slug)
    _task(conn, task_id)
    conn.commit()


def _observations(conn, task_id: str = "T-RSI") -> list[dict]:
    rows = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='rsi.observation' "
        "AND task_id=? ORDER BY id", (task_id,)).fetchall()
    return [json.loads(row["payload_json"]) for row in rows]


def test_same_business_key_across_triggers_is_one_observation(tmp_path):
    conn = db.connect(str(tmp_path / "biz.db"))
    try:
        _seed(conn)
        first = rsi.observe_task_done(
            conn, "T-RSI", source="review", trigger="task_done",
            completion_key="closeout:1")
        assert all(item["created"] is True for item in first)

        # A retry/repeated closeout may arrive through a different delivery
        # path, but the business key is identical, so it is the same
        # observation.
        again = rsi.observe_task_done(
            conn, "T-RSI", source="acceptance", trigger="acceptance_done",
            completion_key="closeout:1")
        assert all(item["created"] is False for item in again)
        assert len(_observations(conn, "T-RSI")) == 1
        assert {item["event_id"] for item in again} == {
            item["event_id"] for item in first}
    finally:
        conn.close()


def test_duplicate_delivery_does_not_inflate_evidence_or_counts(tmp_path):
    conn = db.connect(str(tmp_path / "dupes.db"))
    try:
        _seed(conn)
        rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:1")
        for _ in range(3):
            rsi.observe_task_done(
                conn, "T-RSI", source="review", completion_key="closeout:1")

        assert len(_observations(conn, "T-RSI")) == 1
        assert len(rsi.list_observations(conn, "role-a")) == 1
        assert rsi.due(conn, "role-a")["observations"] == 1
    finally:
        conn.close()


def test_distinct_completion_key_creates_a_new_observation(tmp_path):
    conn = db.connect(str(tmp_path / "distinct.db"))
    try:
        _seed(conn)
        rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:1")
        rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:2")
        assert len(_observations(conn, "T-RSI")) == 2
        assert len(rsi.list_observations(conn, "role-a")) == 2
    finally:
        conn.close()


def test_business_key_is_the_tuple_not_a_delimited_string(tmp_path):
    """Two distinct (role, task, key) tuples must never alias through joining."""
    conn = db.connect(str(tmp_path / "tuple.db"))
    try:
        _role(conn, "role-a")
        # Naive "role|task|trigger|key" joining makes these identical strings.
        _task(conn, "T-A")
        _task(conn, "T-A|task_done|K")
        conn.commit()

        rsi.observe_task_done(
            conn, "T-A", source="review", completion_key="K|task_done|Z")
        rsi.observe_task_done(
            conn, "T-A|task_done|K", source="review", completion_key="Z")

        assert len(_observations(conn, "T-A")) == 1
        assert len(_observations(conn, "T-A|task_done|K")) == 1
        assert len(rsi.list_observations(conn, "role-a")) == 2
    finally:
        conn.close()


def test_same_business_key_ignores_payload_drift(tmp_path):
    """Evidence details are not identity: the completion key decides."""
    conn = db.connect(str(tmp_path / "payload.db"))
    try:
        _seed(conn)
        rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:1",
            extra={"feedback": "first"})
        result = rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:1",
            extra={"feedback": "changed on retry"})
        assert all(item["created"] is False for item in result)
        observations = _observations(conn, "T-RSI")
        assert len(observations) == 1
        assert observations[0]["feedback"] == "first"
    finally:
        conn.close()


def test_task_deletion_clears_observation_identity(tmp_path):
    conn = db.connect(str(tmp_path / "delete.db"))
    try:
        _seed(conn)
        rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:1")
        assert conn.execute(
            "SELECT COUNT(*) FROM rsi_observations WHERE task_id='T-RSI'"
        ).fetchone()[0] == 1
        assert tasks_service.delete(conn, "T-RSI", force=True, role="human")
        assert conn.execute(
            "SELECT COUNT(*) FROM rsi_observations WHERE task_id='T-RSI'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_legacy_observation_is_adopted_on_upgrade(tmp_path):
    """Existing observations become the business-key identity, so a post-upgrade
    retry of the same completion does not duplicate evidence."""
    path = tmp_path / "legacy.db"
    conn = db.connect(str(path))
    _seed(conn)
    conn.execute(
        "INSERT INTO events (ts, event_type, task_id, actor_type, actor, "
        "source, source_id, payload_json) VALUES (?,?,?,?,?,?,?,?)",
        (now_iso(), "rsi.observation", "T-RSI", "system", "role-a",
         "rsi_observation", 123456789,
         json.dumps({
             "role": "role-a", "task_id": "T-RSI",
             "completion_key": "closeout:legacy", "trigger": "task_done",
             "source": "review", "observed_at": now_iso()})))
    # Simulate the pre-upgrade database: no identity rows, migration unmarked.
    conn.execute("DELETE FROM rsi_observations")
    conn.execute(
        "DELETE FROM settings WHERE key='schema.rsi_observations_v1'")
    conn.commit()
    conn.close()

    conn = db.connect(str(path))
    try:
        result = rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:legacy")
        assert all(item["created"] is False for item in result)
        assert len(_observations(conn, "T-RSI")) == 1
    finally:
        conn.close()


def test_task_delete_purges_observation_identity_through_rsi_service(tmp_path):
    conn = db.connect(str(tmp_path / "delete.db"))
    try:
        _seed(conn)
        rsi.observe_task_done(
            conn, "T-RSI", source="review", completion_key="closeout:1")
        assert conn.execute(
            "SELECT COUNT(*) FROM rsi_observations WHERE task_id='T-RSI'"
        ).fetchone()[0] == 1

        assert tasks_service.delete(conn, "T-RSI") is True

        assert conn.execute(
            "SELECT COUNT(*) FROM rsi_observations WHERE task_id='T-RSI'"
        ).fetchone()[0] == 0
    finally:
        conn.close()
