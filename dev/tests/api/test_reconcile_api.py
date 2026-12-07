"""System reconciliation read/repair API (#43)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers

OLD = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()


def _seed(app) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, created_at, expires_at) "
            "VALUES ('tok-old','worker',?,?)", (OLD, OLD))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R-old','worker','T-old','running',?)", (OLD,))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES ('W-old','T-old','{}','running',?,?)",
            (OLD, OLD))
        conn.execute(
            "INSERT INTO role_task_sessions (role_slug, task_key, session_id, "
            "runtime_id, status, created_at, updated_at, slice_key) "
            "VALUES ('worker','T-old::slice::A','s-old','rt-missing','idle',?,?,'A')",
            (OLD, OLD))
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_reconcile_read_and_stale_run_repair(client, app):
    _seed(app)
    read = await client.get(f"{API}/system/reconcile")
    assert read.status_code == 200, read.text
    body = read.json()
    assert body["counts"]["expired_role_tokens"] == 1
    assert body["counts"]["stale_runs"] == 1
    assert body["counts"]["stale_workflows"] == 1
    assert body["counts"]["legacy_context_slots"] == 1

    denied = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs"}, headers=auth_headers("worker"))
    assert denied.status_code == 403, denied.text

    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs"}, headers=human_headers())
    assert repaired.status_code == 200, repaired.text
    payload = repaired.json()
    assert payload["changed"] == 1
    assert payload["after"]["counts"]["stale_runs"] == 0

    conn = sqlite3.connect(app.state.db_path)
    try:
        assert conn.execute(
            "SELECT status FROM runs WHERE id='R-old'").fetchone()[0] == "abandoned"
        assert conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action='reconcile.repair'"
        ).fetchone()[0] == 1
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_reconcile_read_denied_for_agent_token(client, app):
    """P0-6: 运行态对账读接口仅 human 可读，agent token 跨任务读取返回 403。"""
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, task_id, created_at) "
            "VALUES ('tok-agent','worker','T-any',?)", (now_iso(),))
        conn.commit()
    finally:
        conn.close()

    denied = await client.get(
        f"{API}/system/reconcile", headers={"X-Anvil-Session": "tok-agent"})
    assert denied.status_code == 403, denied.text

    allowed = await client.get(f"{API}/system/reconcile", headers=human_headers())
    assert allowed.status_code == 200, allowed.text


@pytest.mark.asyncio
async def test_reconcile_repairs_tokens_workflows_and_legacy_slots(client, app):
    _seed(app)
    for action, expected in (
            ("expired_tokens", "expired_role_tokens"),
            ("stale_workflows", "stale_workflows"),
            ("legacy_context_slots", "legacy_context_slots")):
        result = await client.post(
            f"{API}/system/reconcile/repair",
            json={"action": action}, headers=human_headers())
        assert result.status_code == 200, result.text
        assert result.json()["after"]["counts"][expected] == 0

    bad = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "missing_runtimes"}, headers=human_headers())
    assert bad.status_code == 422


def _seed_run(app, run_id: str, status: str, *,
              suspend_kind: str | None = None) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "suspend_kind) VALUES (?, 'worker', 'T1', ?, ?, ?)",
            (run_id, status, OLD, suspend_kind))
        conn.commit()
    finally:
        conn.close()


def _run_status(app, run_id: str) -> str:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_repair_never_overwrites_run_completed_after_report(client, app):
    _seed_run(app, "R-race", "running")
    read = await client.get(f"{API}/system/reconcile")
    assert read.json()["counts"]["stale_runs"] == 1

    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "UPDATE runs SET status='completed', ended_at=? WHERE id='R-race'",
            (OLD,))
        conn.commit()
    finally:
        conn.close()

    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs"}, headers=human_headers())
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["changed"] == 0
    assert _run_status(app, "R-race") == "completed"


def _seed_live_run(app, run_id: str) -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES (?, 'worker', 'T1', 'running', ?)", (run_id, now_iso()))
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_repair_accepts_report_time_snapshot(client, app):
    """#review-B9: the API forwards the report-time snapshot to the service.

    A run that is still ``running`` but no longer past the staleness cutoff is
    not in a fresh report; repairing against the original snapshot must still
    act on it (report-time state-set semantics), while an un-snapshotted repair
    finds nothing.
    """
    _seed_live_run(app, "R-live")

    fresh = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs"}, headers=human_headers())
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["changed"] == 0

    snapshot = {
        "stale_runs": [{
            "run_id": "R-live", "role_slug": "worker", "task_id": "T1",
            "status": "running", "started_at": now_iso(), "suspend_kind": None,
        }]
    }
    snapped = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs", "snapshot": snapshot},
        headers=human_headers())
    assert snapped.status_code == 200, snapped.text
    assert snapped.json()["changed"] == 1
    assert _run_status(app, "R-live") == "abandoned"


@pytest.mark.asyncio
async def test_repair_rejects_non_object_snapshot(client, app):
    bad = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs", "snapshot": ["not", "an", "object"]},
        headers=human_headers())
    assert bad.status_code == 422, bad.text


@pytest.mark.asyncio
async def test_repair_waiting_human_requires_explicit_confirmation(client, app):
    _seed_run(app, "R-waiting", "suspended", suspend_kind="waiting_human")

    read = await client.get(f"{API}/system/reconcile")
    assert read.json()["counts"]["stale_runs"] == 0

    default = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs"}, headers=human_headers())
    assert default.status_code == 200, default.text
    assert default.json()["changed"] == 0
    assert _run_status(app, "R-waiting") == "suspended"

    confirmed = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_runs", "confirm_run_ids": ["R-waiting"]},
        headers=human_headers())
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["changed"] == 1
    assert _run_status(app, "R-waiting") == "abandoned"


@pytest.mark.asyncio
async def test_state_drift_report_and_explicit_human_repair(client, app, monkeypatch):
    """#164：漂移在报告里可见；tick/读取不修复，只有 human 显式修复才 pump。"""
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, assignee, scope_paths_json, "
            "acceptance_json, created_at, updated_at) "
            "VALUES ('T-drift','t','in_review','worker','[]','[]',?,?)",
            (OLD, OLD))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R-drift','worker','T-drift','running',?)", (OLD,))
        conn.commit()
    finally:
        conn.close()

    read = await client.get(f"{API}/system/reconcile")
    assert read.status_code == 200, read.text
    assert read.json()["counts"]["state_drift"] == 1
    assert read.json()["state_drift"][0]["run_id"] == "R-drift"

    class _Orch:
        def __init__(self):
            self.pumps: list[tuple[str, str]] = []

        def pump(self, db_path, run_id, event, payload):
            self.pumps.append((run_id, event))
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "UPDATE runs SET status='reviewing' WHERE id=?", (run_id,))
                conn.commit()
            finally:
                conn.close()

        def resume_review(self, db_path, run_id, approve):  # pragma: no cover
            return False

    orch = _Orch()
    monkeypatch.setattr(app.state, "orchestrator", orch)
    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "state_drift"}, headers=human_headers())
    assert repaired.status_code == 200, repaired.text
    body = repaired.json()
    assert body["changed"] == 1
    assert body["after"]["counts"]["state_drift"] == 0
    assert orch.pumps == [("R-drift", "submit")]
    assert _run_status(app, "R-drift") == "reviewing"


# ---------------------------------------------------------------------------
# v1.81 fix: waiting-human workflows require explicit confirmation.
# ---------------------------------------------------------------------------

def _seed_waiting_workflow(app, *, wid="W-wait", task_id="T-wait",
                           did="D-wait") -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, scope_paths_json, "
            "acceptance_json, created_at, updated_at) "
            "VALUES (?,?,?, '[]','[]',?,?)",
            (task_id, "t", "in_progress", OLD, OLD))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES (?,?,'{}','running',?,?)",
            (wid, task_id, OLD, OLD))
        conn.execute(
            "INSERT INTO decision_requests (id, task_id, workflow_id, "
            "execution_no, slice_id, questions_json, state, created_at) "
            "VALUES (?,?,?,1,'S1','[]','pending',?)",
            (did, task_id, wid, OLD))
        conn.commit()
    finally:
        conn.close()


def _workflow_status(app, wid="W-wait") -> str:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT status FROM workflows WHERE id=?", (wid,)).fetchone()[0]
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_repair_waiting_human_workflow_requires_confirmation(client, app):
    _seed_waiting_workflow(app)

    read = await client.get(f"{API}/system/reconcile")
    assert read.status_code == 200, read.text
    assert read.json()["counts"]["stale_workflows"] == 0

    default = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_workflows"}, headers=human_headers())
    assert default.status_code == 200, default.text
    assert default.json()["changed"] == 0
    assert _workflow_status(app) == "running"

    confirmed = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_workflows", "confirm_workflow_ids": ["W-wait"]},
        headers=human_headers())
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["changed"] == 1
    assert _workflow_status(app) == "terminated"


@pytest.mark.asyncio
async def test_repair_rejects_invalid_confirm_workflow_ids(client, app):
    bad = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_workflows", "confirm_workflow_ids": "W-wait"},
        headers=human_headers())
    assert bad.status_code == 422, bad.text


# ---------------------------------------------------------------------------
# Ticket #290: termination closes orphaned pending packets and makes the task
# recoverable (closed -> reopen -> todo) only after human confirmation.
# ---------------------------------------------------------------------------

def _seed_pending_packet_workflow(app, *, wid="W-pkt", task_id="T-pkt",
                                  pid="P-pkt") -> None:
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, scope_paths_json, "
            "acceptance_json, created_at, updated_at) "
            "VALUES (?,?,'in_progress','[]','[]',?,?)",
            (task_id, "t", OLD, OLD))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "created_at, updated_at) VALUES (?,?,'{}','running',?,?)",
            (wid, task_id, OLD, OLD))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "status, gate, kind, updated_at) "
            "VALUES (?,'S1','终审','reviewer','submitted',0,'decision',?)",
            (wid, OLD))
        conn.execute(
            "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
            "step_id, kind, status, authority, question, created_at) "
            "VALUES (?,?,?,1,'S1','decision','pending_human','human','q?',?)",
            (pid, task_id, wid, OLD))
        conn.commit()
    finally:
        conn.close()


def _packet_status(app, pid="P-pkt") -> str:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT status FROM gate_packets WHERE id=?", (pid,)).fetchone()[0]
    finally:
        conn.close()


def _task_status(app, tid="T-pkt") -> str:
    conn = sqlite3.connect(app.state.db_path)
    try:
        return conn.execute(
            "SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0]
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_repair_confirmed_termination_cancels_orphaned_pending_packet(
        client, app):
    _seed_pending_packet_workflow(app)

    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_workflows", "confirm_workflow_ids": ["W-pkt"]},
        headers=human_headers())

    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["changed"] == 1
    assert _workflow_status(app, "W-pkt") == "terminated"
    assert _packet_status(app) == "superseded"


@pytest.mark.asyncio
async def test_repair_confirmed_termination_closes_task_with_audit(client, app):
    _seed_pending_packet_workflow(app)

    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_workflows", "confirm_workflow_ids": ["W-pkt"]},
        headers=human_headers())
    assert repaired.status_code == 200, repaired.text

    assert _task_status(app) == "closed"
    conn = sqlite3.connect(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT role_slug, json_extract(payload_json, '$.workflow_id'), "
            "       json_extract(payload_json, '$.reason') "
            "FROM audit WHERE task_id='T-pkt' "
            "AND action='close_after_termination'").fetchone()
    finally:
        conn.close()
    assert row is not None, "termination/close must be audited"
    assert row[0] == "human"
    assert row[1] == "W-pkt"
    assert row[2]  # why


@pytest.mark.asyncio
async def test_repair_without_confirmation_leaves_waiting_task_open(client, app):
    """No human confirmation -> no auto-terminate, no auto-close."""
    _seed_pending_packet_workflow(app)

    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_workflows"}, headers=human_headers())

    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["changed"] == 0
    assert _workflow_status(app, "W-pkt") == "running"
    assert _packet_status(app) == "pending_human"
    assert _task_status(app) == "in_progress"


@pytest.mark.asyncio
async def test_closed_task_reopens_to_todo_after_terminated_workflow(client, app):
    _seed_pending_packet_workflow(app)
    repaired = await client.post(
        f"{API}/system/reconcile/repair",
        json={"action": "stale_workflows", "confirm_workflow_ids": ["W-pkt"]},
        headers=human_headers())
    assert repaired.status_code == 200, repaired.text
    assert _task_status(app) == "closed"

    reopened = await client.post(
        f"{API}/tasks/T-pkt/reopen", headers=human_headers())
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["status"] == "todo"
