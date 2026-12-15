"""Production f8bf126f follow-up: resume-and-retry must clear task/role circuit,
provider failures need a retryable step card with ids/class, and old quota cards
must learn the workflow/step metadata.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("anvil.main")

from anvil import config  # noqa: E402
from anvil.db import connect, open_conn  # noqa: E402
from anvil.services import dispatch_policy as policy  # noqa: E402
from anvil.services import human_todos  # noqa: E402
from anvil.services import runs as runs_service  # noqa: E402
from anvil.services import workflow as wf_service  # noqa: E402
from anvil.services import workflow_execution  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, human_headers, role_payload,
)

RUNTIME = "rt-quota-resume-fix"
ROLE = "quota-resume-role"
OTHER_ROLE = "quota-other-role"
TASK_ID = "T-QUOTA-RESUME"
OTHER_TASK = "T-QUOTA-OTHER"


def _seed_api_state(app, *, step_status: str = "failed",
                    next_retry_at: str | None = None):
    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        for slug in (ROLE, OTHER_ROLE):
            conn.execute(
                "INSERT OR IGNORE INTO roles (slug,display_name,home_path,"
                "definition_json,created_at,updated_at,enabled) "
                "VALUES (?,?,?,?,?,?,1)",
                (slug, slug, f"/tmp/{slug}",
                 json.dumps(role_payload(slug, runtime={"id": RUNTIME})),
                 stamp, stamp))
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?, 'in_progress',?,?)",
            (TASK_ID, "resume retry probe", stamp, stamp))
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES (?,?, 'in_progress',?,?)",
            (OTHER_TASK, "other probe", stamp, stamp))
        conn.commit()
        wf = wf_service.create_workflow(
            conn, TASK_ID, {"steps": [
                {"id": "S1", "title": "x", "role": ROLE}]})
        conn.execute(
            "UPDATE workflow_steps SET status=?, failure_reason='quota_exhausted', "
            "summary='provider limit', recovery_count=2, next_retry_at=? "
            "WHERE workflow_id=? AND step_id='S1'",
            (step_status, next_retry_at, wf["id"]))
        now = datetime.now(timezone.utc)
        # Three consecutive transient failures open the (task, role) circuit.
        for i in range(3):
            at = (now - timedelta(minutes=i + 1)).isoformat()
            conn.execute(
                "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
                "started_at, ended_at) VALUES (?,?,?,'failed','agent_exit_1',?,?)",
                (f"{TASK_ID}-TF{i}", ROLE, TASK_ID, at, at))
        # A provider failure on another task/role opens the runtime circuit.
        at = (now - timedelta(seconds=30)).isoformat()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "started_at, ended_at) VALUES (?,?,?,'failed','quota_exhausted',?,?)",
            ("R-OTHER-QUOTA", OTHER_ROLE, OTHER_TASK, at, at))
        conn.commit()
        return wf["id"]
    finally:
        conn.close()


async def test_resume_and_retry_clears_task_role_circuit_and_requeues(client, app):
    wid = _seed_api_state(app, step_status="failed")
    conn = open_conn(app.state.db_path)
    try:
        task = dict(conn.execute(
            "SELECT id, title, status FROM tasks WHERE id=?", (TASK_ID,)).fetchone())
        before = policy.evaluate(conn, task, ROLE, audit=False)
        assert before.outcome in (policy.OUTCOME_CIRCUIT_OPEN,
                                  policy.OUTCOME_PAUSED_BY_QUOTA)
    finally:
        conn.close()

    resp = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"reason": "provider recovered",
              "retry": {"workflow_id": wid, "step_id": "S1"}},
        headers=human_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["retry"]["retried"] is True

    conn = open_conn(app.state.db_path)
    try:
        task = dict(conn.execute(
            "SELECT id, title, status FROM tasks WHERE id=?", (TASK_ID,)).fetchone())
        after = policy.evaluate(conn, task, ROLE, audit=False)
        assert after.outcome == policy.OUTCOME_ALLOW
        markers = conn.execute(
            "SELECT scope, scope_key FROM dispatch_circuit_resets "
            "WHERE scope='task_role'").fetchall()
        assert ("task_role", f"{TASK_ID}::{ROLE}") in [
            (m["scope"], m["scope_key"]) for m in markers]
        step = conn.execute(
            "SELECT status, next_retry_at, recovery_count FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
        assert step["status"] == "pending"
        assert step["next_retry_at"] is None
        assert step["recovery_count"] == 0
    finally:
        conn.close()


async def test_resume_and_retry_can_reset_pending_backoff_step(client, app):
    wid = _seed_api_state(
        app, step_status="pending",
        next_retry_at="2999-01-01T00:00:00+00:00")

    resp = await client.post(
        f"{API}/control/runtime-circuits/{RUNTIME}/resume",
        json={"reason": "provider recovered",
              "retry": {"workflow_id": wid, "step_id": "S1"}},
        headers=human_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["retry"]["retried"] is True

    conn = open_conn(app.state.db_path)
    try:
        step = conn.execute(
            "SELECT status, summary, next_retry_at, recovery_count "
            "FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
            (wid,)).fetchone()
        assert step["status"] == "pending"
        assert step["summary"] is None
        assert step["next_retry_at"] is None
        assert step["recovery_count"] == 0
    finally:
        conn.close()


@pytest.fixture
def db(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "recovery.db"))
    stamp = now_iso()
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        ("dev", "dev", str(data / "agents" / "dev"),
         json.dumps({"runtime": {"id": RUNTIME}}), stamp, stamp))
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','task','in_progress',?,?)", (stamp, stamp))
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


def _running_step(conn, *, wid: str | None = None):
    if wid is None:
        wf = wf_service.create_workflow(conn, "T1", {"steps": [
            {"id": "S1", "title": "x", "role": "dev"}]})
        wid = wf["id"]
    stamp = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "started_at) VALUES ('R1','dev','T1','running',?,'S1',?)",
        (wid, stamp))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', started_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (stamp, wid))
    conn.commit()
    return wid


def test_provider_failure_creates_step_card_with_ids_and_class(db):
    from tests.inbox_support import collect_inbox

    wid = _running_step(db)
    workflow_execution.fail_step(
        db, wid, "S1", "步骤停滞：3 次唤醒后仍未提交", "quota_exhausted",
        failure_class="quota_exhausted")

    todos = db.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchall()
    assert len(todos) == 1
    todo = todos[0]
    ctx = json.loads(todo["context"])
    assert ctx["workflow_id"] == wid
    assert ctx["step_id"] == "S1"
    assert ctx["failure_class"] == "quota_exhausted"
    assert "quota_exhausted" in ctx["reason"]
    assert "step_stalled" not in ctx["reason"]
    assert todo["blocking"] == 0
    assert todo["kind"] == "l2_request"
    items = [i for i in collect_inbox(db)["items"]
             if i["id"] == f"step_failure:{wid}:S1"]
    assert len(items) == 1
    assert items[0]["kind"] == "blocker"
    assert items[0]["meta"]["workflow_id"] == wid
    assert items[0]["meta"]["step_id"] == "S1"
    activity = db.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' "
        "AND kind='comment' ORDER BY id DESC LIMIT 1").fetchone()
    comment = json.loads(activity["payload_json"])
    assert "quota_exhausted" in comment["body"]
    assert "自动恢复 0 次" not in comment["body"]
    assert "恢复运行时并重试" in comment["body"]
    assert comment["failure_class"] == "quota_exhausted"


def test_direct_human_retry_also_clears_task_role_circuit(db):
    wid = _running_step(db)
    now = datetime.now(timezone.utc)
    db.execute(
        "UPDATE workflow_steps SET status='failed', failure_reason='quota_exhausted' "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))
    old = (now - timedelta(minutes=10)).isoformat()
    db.execute(
        "UPDATE runs SET status='failed', failure_class='agent_exit_1', "
        "ended_at=?, started_at=? WHERE id='R1'", (old, old))
    for i in range(3):
        at = (now - timedelta(minutes=i + 1)).isoformat()
        db.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "started_at, ended_at) VALUES (?,?,?,'failed','agent_exit_1',?,?)",
            (f"T1-TF{i}", "dev", "T1", at, at))
    db.commit()
    task = dict(db.execute(
        "SELECT id, title, status FROM tasks WHERE id='T1'").fetchone())
    assert policy.evaluate(db, task, "dev", audit=False).outcome == (
        policy.OUTCOME_CIRCUIT_OPEN)

    wf_service.retry_step(db, wid, "S1")

    assert policy.evaluate(db, task, "dev", audit=False).outcome == (
        policy.OUTCOME_ALLOW)
    step = db.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone()
    assert step["status"] == "pending"


def test_step_stalled_card_reason_includes_failure_class(db, monkeypatch):
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", False)
    wid = _running_step(db)
    workflow_execution.fail_step(
        db, wid, "S1", "步骤停滞：3 次唤醒后仍未提交", "step_stalled",
        failure_class="step_stalled")

    todo = db.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchone()
    assert todo is not None
    ctx = json.loads(todo["context"])
    assert ctx["failure_class"] == "step_stalled"
    assert "step_stalled" in ctx["reason"]


def test_existing_quota_incident_card_learns_workflow_step_metadata(db):
    task = db.execute("SELECT id, title, status FROM tasks WHERE id='T1'").fetchone()
    # First failure: a plain (no workflow/step) run creates the incident card.
    run1 = runs_service.create_run(db, "dev", "T1")
    runs_service.set_status(db, run1["id"], "running",
                            from_statuses=("created",))
    runs_service.set_status(
        db, run1["id"], "failed", ended_at=now_iso(),
        failure_class="quota_exhausted",
        failure_log_tail_ref={"kind": "run_log", "run_id": run1["id"]},
        from_statuses=("running",))
    todo = db.execute(
        "SELECT * FROM human_todos WHERE source='blocker_escalation'").fetchone()
    assert todo is not None
    ctx = json.loads(todo["context"])
    assert ctx["runtime_quota_incident"]["workflow_id"] is None

    # A later step failure on the same incident supplies workflow/step ids.
    wid = _running_step(db)
    runs_service.set_status(
        db, "R1", "failed", ended_at=now_iso(),
        failure_class="quota_exhausted",
        failure_log_tail_ref={"kind": "run_log", "run_id": "R1"},
        from_statuses=("running",))
    todo = db.execute(
        "SELECT * FROM human_todos WHERE source='blocker_escalation'").fetchone()
    ctx = json.loads(todo["context"])
    assert ctx["runtime_quota_incident"]["workflow_id"] == wid
    assert ctx["runtime_quota_incident"]["step_id"] == "S1"
    assert task["id"] == "T1"
