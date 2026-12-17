"""API contract for the derived ``awaiting_human`` display state (#287).

Ticket #286 added the shared predicate and the task read model already computes
the additive ``awaiting_human`` / ``awaiting_human_reason`` fields. This suite
locks the *external* contract: ``GET /tasks`` and ``GET /tasks/{id}`` expose the
fields for S1-S8 and keep the negative cases (N1-N7) at 进行中. ``tasks.status``
values and semantics stay untouched; the fields are additive.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import open_conn
from anvil.services import tasks as tasks_service
from tests.conftest import API, auth_headers

OLD = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()


# ---------------------------------------------------------------------------
# Seed helpers (same shapes as tests/test_human_wait.py)
# ---------------------------------------------------------------------------

def _task(conn, tid="T1", *, status="in_progress", archived_at=None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, archived_at, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,'[]','[]',?,?)",
        (tid, "t", status, archived_at, OLD, OLD))
    conn.commit()


def _workflow(conn, wid="W1", tid="T1", *, status="running",
              definition=None) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, json.dumps(definition or {}), status, OLD, OLD))
    conn.commit()


def _step(conn, wid="W1", step_id="S1", *, status="running", gate=0,
          kind="task", role="dev") -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, submitted_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (wid, step_id, "step", role, status, gate, kind,
         OLD if status == "submitted" else None, OLD))
    conn.commit()


def _packet(conn, *, pid="P1", wid="W1", task_id="T1", step_id="S1",
            status="pending_human", kind="decision") -> None:
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, status, authority, question, created_at) "
        "VALUES (?,?,?,1,?,?,?,'human','q?',?)",
        (pid, task_id, wid, step_id, kind, status, OLD))
    conn.commit()


def _run(conn, *, rid="R1", wid="W1", task_id="T1", role="dev",
         status="suspended", suspend_kind=None, step_id="S1",
         cycle_key=None, started_at=OLD) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "cycle_key, status, suspend_kind, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (rid, role, task_id, wid, step_id, cycle_key, status, suspend_kind,
         started_at))
    conn.commit()


def _slice_decision(conn, *, did="D1", wid="W1", task_id="T1", state="pending",
                    slice_id="S1") -> None:
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES (?,?,?,1,?,'[]',?,?)",
        (did, task_id, wid, slice_id, state, OLD))
    conn.commit()


def _board(conn, task_id="T1", *, status="completed") -> None:
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, "
        "updated_at, completed_at) VALUES (?,?,?,?,?)",
        (task_id, status, OLD, OLD, OLD if status == "completed" else None))
    conn.commit()


def _finding(conn, fid="F1", task_id="T1", *, status="submitted") -> None:
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "created_at, updated_at) VALUES (?,?,'reviewer',?,?,?)",
        (fid, task_id, status, OLD, OLD))
    conn.commit()


def _human_mention(conn, task_id="T1", role="dev", *, step_id="S1",
                   wid="W1") -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at) VALUES ('R-legacy',? ,? ,? ,?,'running',?)",
        (role, task_id, wid, step_id, OLD))
    conn.commit()
    tasks_service.mention(conn, task_id, role, "human", "请确认",
                          step_id=step_id, run_id="R-legacy",
                          need_reply=True, park=True)


@pytest.fixture
def conn(app):
    c = open_conn(app.state.db_path)
    try:
        yield c
    finally:
        c.close()


async def _detail(client, tid="T1") -> dict:
    r = await client.get(f"{API}/tasks/{tid}", headers=auth_headers())
    assert r.status_code == 200, r.text
    return r.json()


async def _list_task(client, tid="T1") -> dict:
    r = await client.get(f"{API}/tasks", headers=auth_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    return next(task for task in body if task["id"] == tid)


# ---------------------------------------------------------------------------
# S1-S7 positive: detail and list expose awaiting=true + the documented reason.
# ---------------------------------------------------------------------------

def _seed_s1(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)


def _seed_s2(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="submitted", gate=1, kind="task")


def _seed_s3(conn):
    _task(conn); _workflow(conn)
    _step(conn, status="submitted", kind="decision")
    _packet(conn)


def _seed_s4(conn):
    _task(conn); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")


def _seed_s5(conn):
    _task(conn); _workflow(conn)
    _slice_decision(conn)


def _seed_s6(conn):
    _task(conn); _workflow(conn)
    _human_mention(conn)


def _seed_s7(conn):
    # S7 is final-review scoped: the completed board waits at in_review.
    _task(conn, status="in_review")
    _workflow(conn, status="done")
    _board(conn)
    _finding(conn, status="submitted")


def _seed_s8(conn):
    """Acceptance step awaiting a human decision (#292)."""
    _task(conn)
    _workflow(conn, definition={"steps": [
        {"id": "S1", "title": "最终验收", "accepts_task": True,
         "kind": "decision"}]})
    _step(conn, status="submitted", kind="decision")
    _packet(conn)


POSITIVE_CASES = [
    pytest.param(_seed_s1, "decision", id="S1-pending-decision-packet"),
    pytest.param(_seed_s2, "gate", id="S2-gate-submitted"),
    pytest.param(_seed_s3, "decision", id="S3-decision-submitted-pending-packet"),
    pytest.param(_seed_s4, "mention", id="S4-suspended-waiting-human"),
    pytest.param(_seed_s5, "slice_decision", id="S5-pending-slice-decision"),
    pytest.param(_seed_s6, "mention", id="S6-legacy-human-mention"),
    pytest.param(_seed_s7, "findings", id="S7-completed-board-submitted-finding"),
    pytest.param(_seed_s8, "acceptance", id="S8-acceptance-pending-packet"),
]


def _expected_seed_status(reason: str) -> str:
    return "in_review" if reason == "findings" else "in_progress"


@pytest.mark.parametrize("seed,reason", POSITIVE_CASES)
async def test_task_detail_exposes_awaiting_human(client, conn, seed, reason):
    if reason == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
    seed(conn)
    task = await _detail(client)
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == reason
    # The persisted status is untouched: derived state is display-only.
    assert task["status"] == _expected_seed_status(reason)


@pytest.mark.parametrize("seed,reason", POSITIVE_CASES)
async def test_task_list_exposes_awaiting_human(client, conn, seed, reason):
    if reason == "acceptance":
        config.ACCEPTANCE_STEP_ENABLED = True
    seed(conn)
    task = await _list_task(client)
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == reason
    assert task["status"] == _expected_seed_status(reason)


async def test_acceptance_reason_hidden_when_feature_flag_off(client, conn):
    """#293: flag off must not promise 「通过即结项」 for the old approval path."""
    config.ACCEPTANCE_STEP_ENABLED = False
    _seed_s8(conn)
    task = await _list_task(client)
    assert task["awaiting_human"] is True
    assert task["awaiting_human_reason"] == "decision"


# ---------------------------------------------------------------------------
# N1-N7 negative: no derived wait, status stays 进行中.
# ---------------------------------------------------------------------------

def _seed_n1(conn):
    _task(conn); _workflow(conn)
    _step(conn, step_id="S1", status="running")
    _step(conn, step_id="S2", status="pending")


def _seed_n2(conn):
    _task(conn)
    _workflow(conn, status="done")
    _board(conn, status="in_progress")
    _finding(conn, status="submitted")


def _seed_n3(conn):
    _task(conn); _workflow(conn)
    conn.execute(
        "INSERT INTO tasks (id, title, status, parent_id, type, scope_paths_json, "
        "acceptance_json, created_at, updated_at) "
        "VALUES ('T-CHILD','c','in_progress','T1','delegation','[]','[]',?,?)",
        (OLD, OLD))
    conn.commit()


def _seed_n4(conn):
    _task(conn); _workflow(conn)
    _step(conn, step_id="S1", status="running")
    conn.execute("UPDATE tasks SET review_rejected_at=? WHERE id='T1'", (OLD,))
    conn.commit()


def _seed_n5(conn):
    _task(conn)
    _workflow(conn, status="terminated")
    _step(conn, status="submitted", kind="decision")
    _packet(conn)


def _seed_n6(conn):
    _task(conn, status="in_review"); _workflow(conn)
    _step(conn, status="running", kind="decision")
    _packet(conn)


def _seed_n7(conn):
    _task(conn, status="done"); _workflow(conn)
    _run(conn, status="suspended", suspend_kind="waiting_human")


NEGATIVE_CASES = [
    pytest.param(_seed_n1, "in_progress", id="N1-automatic-work-remains"),
    pytest.param(_seed_n2, "in_progress", id="N2-board-rework"),
    pytest.param(_seed_n3, "in_progress", id="N3-open-child-task"),
    pytest.param(_seed_n4, "in_progress", id="N4-review-rejected-rework"),
    pytest.param(_seed_n5, "in_progress", id="N5-terminated-orphan-packet"),
    pytest.param(_seed_n6, "in_review", id="N6-task-in-review"),
    pytest.param(_seed_n7, "done", id="N7-task-done"),
]


@pytest.mark.parametrize("seed,status", NEGATIVE_CASES)
async def test_task_detail_negative_cases_stay_normal(client, conn, seed, status):
    seed(conn)
    task = await _detail(client)
    assert task["awaiting_human"] is False
    assert task["awaiting_human_reason"] is None
    assert task["status"] == status


@pytest.mark.parametrize("seed,status", NEGATIVE_CASES)
async def test_task_list_negative_cases_stay_normal(client, conn, seed, status):
    seed(conn)
    task = await _list_task(client)
    assert task["awaiting_human"] is False
    assert task["awaiting_human_reason"] is None
    assert task["status"] == status


# ---------------------------------------------------------------------------
# Additive contract: a brand-new task carries the fields without a workflow.
# ---------------------------------------------------------------------------

async def test_plain_task_exposes_false_awaiting_fields(client):
    created = await client.post(
        f"{API}/tasks", headers=auth_headers(),
        json={"id": "T-PLAIN", "title": "plain"})
    assert created.status_code == 201, created.text
    task = created.json()
    assert task["awaiting_human"] is False
    assert task["awaiting_human_reason"] is None
    assert task["status"] == "todo"
