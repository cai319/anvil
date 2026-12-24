"""Acceptance baseline (#411): quota classification on the watchdog path.

The exit-0/None path is pinned in
``tests/graph/test_process_exit_failure_taxonomy.py``. These tests cover the
other producer of terminal step failures: the stalled-step watchdog.

* a persisted provider failure class wins over ``step_stalled``, opens the runtime
  quota incident/circuit, raises one escalation card and schedules backoff;
* a non-quota stall raises one non-blocking ``step_failure`` card and does not
  open a quota incident.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import dispatch_policy as policy
from anvil.services import human_todos
from anvil.services import runtime as runtime_service
from anvil.services import runtime_quota
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

RUNTIME = "rt-watchdog"
ROLE = "watchdog-role"


class _Orch:
    def __init__(self) -> None:
        self.pumped: list[tuple] = []

    def pump(self, db_path, run_id, event, payload):
        self.pumped.append((run_id, event))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 60)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 2)

    db_path = str(tmp_path / "accept-watchdog.db")
    conn = connect(db_path)
    now = now_iso()
    runtime_service.register(
        conn, id=RUNTIME, display_name=RUNTIME,
        executable_path="/bin/true", status="ready", capabilities={})
    conn.execute(
        "INSERT INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
        (ROLE, ROLE, str(tmp_path / "role"),
         json.dumps({"runtime": {"id": RUNTIME}}), now, now))
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T-WATCH','watchdog','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(
        conn, "T-WATCH", {"steps": [{
            "id": "S1", "title": "stalled", "role": ROLE}]})
    old = "2000-01-01T00:00:00+00:00"
    log_path = tmp_path / "watchdog-run.log"
    log_path.write_text("", encoding="utf-8")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, log_path, started_at) "
        "VALUES ('R-WATCH',?, 'T-WATCH', 'suspended', ?, 'S1', ?, ?)",
        (ROLE, wf["id"], str(log_path), old))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R-WATCH', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'",
        (old, wf["id"]))
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at) VALUES ('T-WATCH', ?, 'comment', '{}', ?)",
        (ROLE, old))
    conn.commit()
    orch = _Orch()
    try:
        yield conn, Scheduler(db_path, orch), orch, wf["id"], log_path
    finally:
        conn.close()


def _quota_todos(conn) -> list:
    return [
        todo for todo in human_todos.list_open(conn, kinds=["l2_request"])
        if (todo.context or {}).get("runtime_quota_incident", {}).get(
            "runtime_id") == RUNTIME
    ]


def test_watchdog_quota_stall_opens_runtime_incident_with_single_card(env):
    conn, sched, orch, wid, log_path = env
    log_path.write_text(
        "[assistant] 429 Too Many Requests: daily token quota exhausted (TPD)\n",
        encoding="utf-8")
    conn.execute("UPDATE runs SET failure_class='quota_exhausted' WHERE id='R-WATCH'")
    conn.execute(
        "UPDATE workflow_steps SET nudge_count=3, recovery_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    sched._nudge_stalled(conn)

    row = conn.execute(
        "SELECT status, failure_reason, next_retry_at FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
    assert row["status"] == "pending"
    assert row["failure_reason"] == "quota_exhausted"
    assert row["next_retry_at"]
    # Provider-limit auto retry sits in backoff; it does not wake immediately.
    assert orch.pumped == []
    step_card = conn.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchone()
    assert step_card is not None
    step_ctx = json.loads(step_card["context"])
    assert step_ctx["workflow_id"] == wid
    assert step_ctx["step_id"] == "S1"
    assert step_ctx["failure_class"] == "quota_exhausted"
    assert "quota_exhausted" in step_ctx["reason"]
    assert step_card["blocking"] == 0

    incident = runtime_quota.get_incident(conn, RUNTIME)
    assert incident is not None
    assert incident["state"] == runtime_quota.INCIDENT_OPEN
    assert incident["failure_class"] == "quota_exhausted"
    assert incident["escalation_todo_id"]

    todos = _quota_todos(conn)
    assert len(todos) == 1
    assert todos[0].id == incident["escalation_todo_id"]
    assert todos[0].blocking is True

    task = tasks_service.get(conn, "T-WATCH")
    decision = policy.evaluate(
        conn, task, ROLE, audit=False)
    assert decision.outcome == policy.OUTCOME_PAUSED_BY_QUOTA
    assert decision.scope == policy.SCOPE_RUNTIME
    assert decision.enforced is True

    # Re-running the watchdog for an already-failed step does not duplicate
    # the incident card.
    sched._nudge_stalled(conn)
    assert len(_quota_todos(conn)) == 1
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runtime_quota_incidents WHERE runtime_id=?",
        (RUNTIME,)).fetchone()["n"] == 1


def test_watchdog_non_quota_stall_raises_single_nonblocking_step_failure_card(
        env, monkeypatch):
    conn, sched, orch, wid, log_path = env
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 20)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 1)
    log_path.write_text("plain crash: TypeError\n", encoding="utf-8")
    conn.execute(
        "UPDATE workflow_steps SET nudge_count=3, recovery_count=1 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    sched._nudge_stalled(conn)

    row = conn.execute(
        "SELECT status, failure_reason FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
    assert row["status"] == "failed"
    assert row["failure_reason"] == "step_stalled"
    assert orch.pumped == []
    assert runtime_quota.get_incident(conn, RUNTIME) is None
    assert _quota_todos(conn) == []

    todos = conn.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchall()
    assert len(todos) == 1
    todo = todos[0]
    assert todo["kind"] == "l2_request"
    assert todo["blocking"] == 0
    context = json.loads(todo["context"])
    assert context["workflow_id"] == wid
    assert context["step_id"] == "S1"
    assert context["runtime_id"] == RUNTIME

    sched._nudge_stalled(conn)
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos WHERE source='step_failure'"
    ).fetchone()["n"] == 1
