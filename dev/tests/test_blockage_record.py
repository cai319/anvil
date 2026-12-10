"""Blockage record with a reason timeline (#304).

Exercises the public starvation module interface only: one record per
``(task, blocker fingerprint)``, gate + run failure as distinct facts, reason
hash dedupe/re-alert, clearing, and legacy ``task_starvation`` readability.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect, migrations
from anvil.services import governance
from anvil.services import runs as runs_service
from anvil.services import starvation as starvation_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


def _role(conn, slug: str, *, max_parallel: int = 2) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        (slug, slug.upper(), f"/tmp/agents/{slug}",
         '{"concurrency": {"max_parallel": %d}}' % max_parallel, now, now))
    conn.commit()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "STARVATION_ALERT_SECONDS", 120)
    conn = connect(str(tmp_path / "t.db"))
    # designer is blocked by the role concurrency gate; pm/owner are not.
    _role(conn, "designer", max_parallel=0)
    _role(conn, "pm")
    _role(conn, "owner")
    now = now_iso()
    parent = tasks_service.create(
        conn, id="P1", title="父任务", assignees=["owner"], planner="pm")
    wf = workflow_service.create_workflow(conn, "P1", {"steps": [
        {"id": "S1", "title": "设计", "role": "owner"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='running', role_slug='owner', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.commit()
    tasks_service.create(
        conn, id="D1", title="委派设计稿", type="delegation",
        parent_id=parent["id"], parent_step_id="S1", assignee="designer",
        created_by="agent:owner")
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def _tick(conn) -> None:
    governance.tick(conn, dispatch=True, plans_only=True)


def _backdate(conn, task_id: str, seconds: int = 180) -> None:
    old = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    conn.execute(
        "UPDATE task_starvation SET first_seen_at=? WHERE task_id=?",
        (old, task_id))
    conn.execute(
        "UPDATE task_blockage SET first_seen_at=? WHERE task_id=?",
        (old, task_id))
    conn.commit()


def test_gate_and_run_failure_coexist_on_one_record(env):
    conn, _ = env
    starvation_service.observe_gate(
        conn, "D1", "designer: role designer concurrency limit 0 reached")
    conn.commit()
    ref = {
        "kind": "run_log", "run_id": "R1", "log_path": "/tmp/r1.log",
        "offset": 10, "bytes": 5, "total_bytes": 15, "url": "/runs/R1/log",
    }
    record = starvation_service.observe_run_failure(
        conn, "D1", "quota_exhausted", ref)
    conn.commit()

    rows = conn.execute(
        "SELECT * FROM task_blockage WHERE task_id='D1'").fetchall()
    assert len(rows) == 1
    assert record["kind"] == "both"
    assert record["gate_blocked_at"]
    assert record["last_run_failed_at"]
    assert record["last_failure_class"] == "quota_exhausted"
    assert record["failure_log_tail_ref"] == ref
    assert [h["kind"] for h in record["reason_history"]] == [
        "gate", "run_failure"]
    assert record["reason_hash"] == starvation_service.reason_hash(
        record["reason"])
    # one record per task/fingerprint; the fingerprint is the parent step.
    assert record["blocker_fingerprint"].startswith("step:")


def test_gate_to_run_failure_via_run_status_path(env):
    conn, _ = env
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','designer','D1','created',?)", (now_iso(),))
    conn.commit()

    assert runs_service.set_status(
        conn, "R1", "failed", ended_at=now_iso(),
        failure_class="quota_exhausted", from_statuses=("created",),
        failure_log_tail_ref={"run_id": "R1", "url": "/runs/R1/log"})

    record = starvation_service.get(conn, "D1")
    assert record is not None
    assert record["last_failure_class"] == "quota_exhausted"
    assert record["failure_log_tail_ref"]["url"] == "/runs/R1/log"


def test_same_reason_dedupes_by_hash_and_reason_change_realerts(env):
    conn, _ = env
    _tick(conn)
    _backdate(conn, "D1")

    assert starvation_service.alert(conn, "D1") is True
    conn.commit()
    first = starvation_service.get(conn, "D1")
    assert first["alert_state"] == "alerted"

    # Same hash: no second alert, no timeline growth.
    same_reason = first["reason"]
    starvation_service.observe_gate(conn, "D1", same_reason)
    assert starvation_service.alert(conn, "D1") is False
    assert len(starvation_service.get(conn, "D1")["reason_history"]) == 1

    # Changed reason -> changed hash -> re-alert.
    starvation_service.observe_gate(
        conn, "D1", "runtime quota exhausted (HTTP 429 / TPD)")
    changed = starvation_service.get(conn, "D1")
    assert changed["reason_hash"] != first["reason_hash"]
    assert len(changed["reason_history"]) == 2
    assert starvation_service.alert(conn, "D1") is True
    conn.commit()


def test_clear_when_task_leaves_todo_or_blocker_resolves(env):
    conn, _ = env
    _tick(conn)
    assert starvation_service.get(conn, "D1") is not None
    assert conn.execute(
        "SELECT 1 FROM task_starvation WHERE task_id='D1'").fetchone()

    # Blocker resolves / explicit clear removes both canonical and legacy rows.
    starvation_service.clear(conn, "D1")
    conn.commit()
    assert starvation_service.get(conn, "D1") is None
    assert conn.execute(
        "SELECT 1 FROM task_starvation WHERE task_id='D1'").fetchone() is None

    # Re-observe, then the task leaves todo -> prune clears the record.
    _tick(conn)
    assert starvation_service.get(conn, "D1") is not None
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='D1'")
    conn.commit()
    _tick(conn)
    assert starvation_service.get(conn, "D1") is None
    assert conn.execute(
        "SELECT 1 FROM task_starvation WHERE task_id='D1'").fetchone() is None


def test_legacy_starvation_row_remains_readable(env):
    conn, _ = env
    old = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    conn.execute(
        "INSERT INTO task_starvation "
        "(task_id, reason, first_seen_at, last_seen_at, alerted_at) "
        "VALUES ('D1','legacy gate reason',?,?,NULL)", (old, old))
    conn.commit()

    record = starvation_service.get(conn, "D1")
    assert record is not None
    assert record["reason"] == "legacy gate reason"
    assert record["first_seen_at"] == old
    assert record["gate_blocked_at"] == old
    assert record["last_failure_class"] is None
    assert record["reason_history"][0]["reason"] == "legacy gate reason"

    # The legacy row still drives the old alert behavior during the transition.
    assert starvation_service.maybe_alert(conn, "D1") is True
    assert conn.execute(
        "SELECT alerted_at FROM task_starvation WHERE task_id='D1'"
    ).fetchone()["alerted_at"]


def test_migration_copies_legacy_rows_into_blockage_table(env):
    conn, _ = env
    old = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
    conn.execute(
        "INSERT INTO task_starvation "
        "(task_id, reason, first_seen_at, last_seen_at, alerted_at) "
        "VALUES ('D1','concurrency',?,?,NULL)", (old, old))
    conn.execute("DELETE FROM task_blockage WHERE task_id='D1'")
    conn.execute("DELETE FROM settings WHERE key='schema.task_blockage_v1'")
    conn.commit()

    migrations._migrate_task_blockage_v1(conn)

    row = conn.execute(
        "SELECT * FROM task_blockage WHERE task_id='D1'").fetchone()
    assert row is not None
    assert row["reason"] == "concurrency"
    assert row["first_seen_at"] == old
    assert row["alert_state"] == "pending"
    assert row["blocker_fingerprint"].startswith("step:")
