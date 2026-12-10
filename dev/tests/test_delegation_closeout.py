"""#302: publisher closeout for delegations that have not been submitted.

Covers the service seam directly: withdraw closes the child and accept-covered
marks it done, both release the parent delegation gate and wake the publisher
exactly once. Audit rows carry actor/reason/outcome/parent-wake result, and a
retried closeout never enqueues a second wake.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.services import workflow_common
from anvil.util import ConflictError, now_iso


def _role(conn, slug: str) -> None:
    now = now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO roles (slug,display_name,home_path,"
        "definition_json,created_at,updated_at,enabled) "
        "VALUES (?,?,?,'{}',?,?,1)",
        (slug, slug.upper(), f"/tmp/agents/{slug}", now, now))


def _seed(conn, *, status: str = "todo") -> dict:
    for slug in ("owner", "worker", "other"):
        _role(conn, slug)
    now = now_iso()
    tasks_service.create(
        conn, id="P1", title="父任务", assignees=["owner"], planner="owner")
    wf = workflow_service.create_workflow(conn, "P1", {"steps": [
        {"id": "S1", "title": "设计", "role": "owner"}]})
    conn.execute(
        "UPDATE workflow_steps SET status='running', role_slug='owner', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    child = tasks_service.create(
        conn, id="D1", title="委派设计稿", type="delegation",
        parent_id="P1", parent_step_id="S1", assignee="worker",
        created_by="agent:owner")
    if status != "todo":
        conn.execute("UPDATE tasks SET status=? WHERE id='D1'", (status,))
    conn.commit()
    child["workflow_id"] = wf["id"]
    return child


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    conn = connect(str(tmp_path / "closeout.db"))
    try:
        yield conn
    finally:
        conn.close()


def _wakes(conn, task_id: str = "P1") -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, task_id, role_slug, workflow_id, step_id, reason, status, note "
        "FROM wake_requests WHERE task_id=? ORDER BY id", (task_id,)).fetchall()]


def _audit(conn, action: str) -> dict:
    row = conn.execute(
        "SELECT role_slug, payload_json FROM audit WHERE task_id='D1' "
        "AND action=? ORDER BY id DESC LIMIT 1", (action,)).fetchone()
    assert row is not None, f"missing audit {action}"
    return {"actor": row["role_slug"], "payload": json.loads(row["payload_json"])}


def _claim(conn, status: str = "working") -> None:
    now = now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO task_role_claims "
        "(task_id, role_slug, status, lease_expires_at, updated_at) "
        "VALUES ('D1','worker',?,NULL,?)", (status, now))
    conn.commit()


def _pending_owner_wake(conn) -> None:
    conn.execute(
        "INSERT INTO wake_requests (task_id, role_slug, workflow_id, step_id, "
        "reason, note, status, attempts, created_at) "
        "VALUES ('D1','worker',NULL,NULL,'delegation.rejected','stale','pending',0,?)",
        (now_iso(),))
    conn.commit()


@pytest.mark.parametrize("status", ["todo", "in_progress"])
def test_withdraw_closes_child_and_wakes_parent_once(env, status):
    conn = env
    _seed(conn, status=status)
    _claim(conn)
    _pending_owner_wake(conn)

    result = tasks_service.withdraw_delegation(
        conn, "D1", "owner", reason="output already covered")

    assert result["status"] == "closed"
    wakes = [w for w in _wakes(conn) if w["reason"] == "delegation.withdrawn"]
    assert len(wakes) == 1
    assert wakes[0]["role_slug"] == "owner"
    assert wakes[0]["step_id"] == "S1"
    assert wakes[0]["workflow_id"] is not None
    assert "output already covered" in wakes[0]["note"]
    assert workflow_common.open_delegations(
        conn, {"task_id": "P1"}, "S1") == []
    assert conn.execute(
        "SELECT status FROM task_role_claims WHERE task_id='D1'").fetchone()[0] \
        == "released"
    assert conn.execute(
        "SELECT status FROM wake_requests WHERE task_id='D1'").fetchone()[0] \
        == "skipped"

    audit = _audit(conn, "delegation.withdraw")
    assert audit["actor"] == "owner"
    assert audit["payload"]["reason"] == "output already covered"
    assert audit["payload"]["outcome"] == "withdrawn"
    assert audit["payload"]["parent_wake"]["status"] == "enqueued"
    assert audit["payload"]["parent_wake"]["reason"] == "delegation.withdrawn"
    assert audit["payload"]["idempotency_key"] == "delegation.withdraw:D1"


@pytest.mark.parametrize("status", ["todo", "in_progress"])
def test_accept_covered_marks_done_and_wakes_parent_once(env, status):
    conn = env
    _seed(conn, status=status)
    _claim(conn)

    result = tasks_service.accept_covered_delegation(
        conn, "D1", "owner", reason="verified by sibling artifact")

    assert result["status"] == "done"
    wakes = [w for w in _wakes(conn) if w["reason"] == "delegation.covered"]
    assert len(wakes) == 1
    assert "verified by sibling artifact" in wakes[0]["note"]
    assert workflow_common.open_delegations(
        conn, {"task_id": "P1"}, "S1") == []
    assert conn.execute(
        "SELECT status FROM task_role_claims WHERE task_id='D1'").fetchone()[0] \
        == "released"

    audit = _audit(conn, "delegation.accept_covered")
    assert audit["actor"] == "owner"
    assert audit["payload"]["outcome"] == "covered"
    assert audit["payload"]["status"] == "done"
    assert audit["payload"]["parent_wake"]["reason"] == "delegation.covered"
    assert audit["payload"]["idempotency_key"] == "delegation.accept_covered:D1"


@pytest.mark.parametrize("action", ["withdraw", "accept-covered"])
def test_closeout_is_rejected_after_owner_submission(env, action):
    conn = env
    _seed(conn)
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='D1'")
    conn.commit()

    with pytest.raises(ConflictError) as exc:
        if action == "withdraw":
            tasks_service.withdraw_delegation(conn, "D1", "owner")
        else:
            tasks_service.accept_covered_delegation(conn, "D1", "owner")
    assert "in_review" in str(exc.value)
    assert "accept/reject" in str(exc.value)


def test_closeout_retry_is_idempotent_and_does_not_duplicate_wake(env):
    conn = env
    _seed(conn)
    tasks_service.withdraw_delegation(conn, "D1", "owner", reason="first")
    tasks_service.withdraw_delegation(conn, "D1", "owner", reason="retry")

    wakes = [w for w in _wakes(conn) if w["reason"] == "delegation.withdrawn"]
    assert len(wakes) == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM audit WHERE task_id='D1' "
        "AND action='delegation.withdraw'").fetchone()[0] == 1


def test_closeout_requires_a_delegation_task(env):
    conn = env
    _seed(conn)
    with pytest.raises(ConflictError) as exc:
        tasks_service.withdraw_delegation(conn, "P1", "owner")
    assert "not a delegation" in str(exc.value)
