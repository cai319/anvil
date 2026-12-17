"""Ticket #294: human-confirmed migration for existing stuck tasks.

External seam: ``anvil migrate-stuck-tasks``. The command is dry-run by
default and only mutates state for explicitly whitelisted task ids. Tests seed
a temporary SQLite database and assert task/workflow/packet/audit state.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from typer.testing import CliRunner

from anvil import db
from anvil_cli.main import app

runner = CliRunner()

NOW = datetime(2026, 1, 10, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=5)).isoformat()
RECENT = (NOW - timedelta(hours=1)).isoformat()
BEFORE_REJECTION = (NOW - timedelta(days=6)).isoformat()


def _connect(tmp_path: Path):
    path = tmp_path / "anvil.db"
    conn = db.connect(str(path))
    return path, conn


def _task(conn, tid: str, *, status: str = "in_progress", title: str | None = None,
          review_rejected_at: str | None = None,
          issue_board_enabled: int = 0) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, review_rejected_at, "
        "issue_board_enabled, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (tid, title or f"task {tid}", status, review_rejected_at,
         issue_board_enabled, OLD, OLD))


def _workflow(conn, wid: str, tid: str, *, status: str,
              termination_reason: str | None = None,
              finished_at: str | None = None) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_by, "
        "created_at, updated_at, termination_reason, terminated_at, finished_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (wid, tid, "{}", status, "human", OLD, OLD, termination_reason,
         OLD if status == "terminated" else None, finished_at))


def _packet(conn, pid: str, tid: str, wid: str, *,
            status: str = "pending_human") -> None:
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, revision, status, authority, question, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, tid, wid, 1, "S1", "decision", 1, status, "human", "q?", OLD))


def _board(conn, tid: str, *, status: str = "completed",
           completed_at: str | None = RECENT) -> None:
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, completed_at, "
        "created_at, updated_at) VALUES (?,?,?,?,?)",
        (tid, status, completed_at, OLD, OLD))


def _seed_stuck(conn, tid: str = "T-STUCK", wid: str = "W-STUCK") -> None:
    _task(conn, tid)
    _workflow(conn, wid, tid, status="terminated",
              termination_reason="reconcile_stale")
    _packet(conn, f"P-{tid[2:]}", tid, wid)


def _audit_rows(conn, task_id: str | None = None) -> list[dict]:
    sql = ("SELECT role_slug, task_id, action, payload_json FROM audit "
           "WHERE action LIKE 'migration.%'")
    params: list = []
    if task_id is not None:
        sql += " AND task_id=?"
        params.append(task_id)
    sql += " ORDER BY id"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _invoke(path: Path, *args: str):
    return runner.invoke(
        app, ["migrate-stuck-tasks", "--db", str(path), *args])


def test_dry_run_reports_stuck_task_and_does_not_write(tmp_path):
    path, conn = _connect(tmp_path)
    _seed_stuck(conn)
    # A healthy running workflow with its own pending packet is not actionable.
    _task(conn, "T-RUN")
    _workflow(conn, "W-RUN", "T-RUN", status="running")
    _packet(conn, "P-RUN", "T-RUN", "W-RUN")
    conn.commit()
    conn.close()

    result = _invoke(path, "--json")

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["mode"] == "dry-run"
    items = {item["task_id"]: item for item in report["items"]}
    assert "T-RUN" not in items
    item = items["T-STUCK"]
    assert item["title"] == "task T-STUCK"
    assert item["status"] == "in_progress"
    assert item["latest_workflow_id"] == "W-STUCK"
    assert item["latest_workflow_status"] == "terminated"
    assert item["termination_reason"] == "reconcile_stale"
    assert item["orphaned_packet_ids"] == ["P-STUCK"]
    assert item["review_rejected_at"] is None
    assert item["recommended_actions"] == ["supersede_packets", "close_task"]

    # Dry-run is strictly read-only.
    check = db.open_conn(str(path))
    try:
        assert check.execute(
            "SELECT status FROM tasks WHERE id='T-STUCK'").fetchone()[0] \
            == "in_progress"
        assert check.execute(
            "SELECT status FROM gate_packets WHERE id='P-STUCK'").fetchone()[0] \
            == "pending_human"
        assert _audit_rows(check) == []
    finally:
        check.close()


def test_apply_whitelist_supersedes_packets_closes_task_and_audits(tmp_path):
    path, conn = _connect(tmp_path)
    _seed_stuck(conn)
    conn.commit()
    conn.close()

    result = _invoke(path, "--apply", "--task-id", "T-STUCK", "--json")

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["mode"] == "apply"
    item = {i["task_id"]: i for i in report["items"]}["T-STUCK"]
    assert item["applied_actions"] == ["supersede_packets", "close_task"]

    check = db.open_conn(str(path))
    try:
        assert check.execute(
            "SELECT status FROM tasks WHERE id='T-STUCK'").fetchone()[0] \
            == "closed"
        assert check.execute(
            "SELECT status FROM gate_packets WHERE id='P-STUCK'").fetchone()[0] \
            == "superseded"
        audits = {row["action"]: row for row in _audit_rows(check, "T-STUCK")}
        assert set(audits) >= {
            "migration.supersede_packets", "migration.close_task"}
        for row in audits.values():
            assert row["role_slug"] is None  # actor=system
            payload = json.loads(row["payload_json"])
            assert payload["reason"]
            assert "before" in payload and "after" in payload
        # The system actor is recorded on the event projection too.
        event = check.execute(
            "SELECT actor_type FROM events "
            "WHERE event_type='audit.migration.close_task'").fetchone()
        assert event is not None and event[0] == "system"
    finally:
        check.close()


def test_apply_report_reflects_post_migration_state(tmp_path):
    """`--apply` output must show the repaired state, not the pre-apply snapshot."""
    path, conn = _connect(tmp_path)
    _seed_stuck(conn)
    conn.commit()
    conn.close()

    result = _invoke(path, "--apply", "--task-id", "T-STUCK", "--json")

    assert result.exit_code == 0, result.output
    item = {i["task_id"]: i for i in json.loads(result.stdout)["items"]}["T-STUCK"]
    assert item["applied_actions"] == ["supersede_packets", "close_task"]
    # The task was just closed: report the converged row, not `[in_progress]`.
    assert item["status"] == "closed"
    assert item["recommended_actions"] == []


def test_apply_does_not_touch_non_whitelisted_or_non_matching_tasks(tmp_path):
    path, conn = _connect(tmp_path)
    _seed_stuck(conn, "T-STUCK", "W-STUCK")
    _seed_stuck(conn, "T-OTHER", "W-OTHER")
    _task(conn, "T-RUN")
    _workflow(conn, "W-RUN", "T-RUN", status="running")
    _packet(conn, "P-RUN", "T-RUN", "W-RUN")
    conn.commit()
    conn.close()

    result = _invoke(path, "--apply", "--task-id", "T-STUCK", "--json")

    assert result.exit_code == 0, result.output
    check = db.open_conn(str(path))
    try:
        assert check.execute(
            "SELECT status FROM tasks WHERE id='T-STUCK'").fetchone()[0] \
            == "closed"
        # Same shape but not whitelisted: untouched.
        assert check.execute(
            "SELECT status FROM tasks WHERE id='T-OTHER'").fetchone()[0] \
            == "in_progress"
        assert check.execute(
            "SELECT status FROM gate_packets WHERE id='P-OTHER'").fetchone()[0] \
            == "pending_human"
        # Non-matching running workflow: untouched.
        assert check.execute(
            "SELECT status FROM tasks WHERE id='T-RUN'").fetchone()[0] \
            == "in_progress"
        assert check.execute(
            "SELECT status FROM gate_packets WHERE id='P-RUN'").fetchone()[0] \
            == "pending_human"
        assert _audit_rows(check, "T-OTHER") == []
        assert _audit_rows(check, "T-RUN") == []
    finally:
        check.close()


def test_second_apply_is_idempotent_and_writes_no_duplicate_audit(tmp_path):
    path, conn = _connect(tmp_path)
    _seed_stuck(conn)
    conn.commit()
    conn.close()

    first = _invoke(path, "--apply", "--task-id", "T-STUCK", "--json")
    assert first.exit_code == 0, first.output
    check = db.open_conn(str(path))
    try:
        audits_after_first = len(_audit_rows(check, "T-STUCK"))
    finally:
        check.close()

    second = _invoke(path, "--apply", "--task-id", "T-STUCK", "--json")
    assert second.exit_code == 0, second.output
    report = json.loads(second.stdout)
    item = {i["task_id"]: i for i in report["items"]}["T-STUCK"]
    assert item["applied_actions"] == []

    check = db.open_conn(str(path))
    try:
        assert len(_audit_rows(check, "T-STUCK")) == audits_after_first
        assert check.execute(
            "SELECT status FROM tasks WHERE id='T-STUCK'").fetchone()[0] \
            == "closed"
        assert check.execute(
            "SELECT status FROM gate_packets WHERE id='P-STUCK'").fetchone()[0] \
            == "superseded"
    finally:
        check.close()


def test_review_rejected_cleared_only_when_rework_completed_after_rejection(
        tmp_path):
    path, conn = _connect(tmp_path)
    # Eligible: latest workflow done and board completed after the rejection.
    _task(conn, "T-CLEAR", review_rejected_at=OLD, issue_board_enabled=1)
    _workflow(conn, "W-CLEAR", "T-CLEAR", status="done", finished_at=RECENT)
    _board(conn, "T-CLEAR", status="completed", completed_at=RECENT)
    # Not eligible: the latest workflow finished before the rejection.
    _task(conn, "T-HOLD", review_rejected_at=OLD, issue_board_enabled=1)
    _workflow(conn, "W-HOLD", "T-HOLD", status="done",
              finished_at=BEFORE_REJECTION)
    _board(conn, "T-HOLD", status="completed", completed_at=BEFORE_REJECTION)
    conn.commit()
    conn.close()

    dry = _invoke(path, "--json")
    assert dry.exit_code == 0, dry.output
    items = {i["task_id"]: i for i in json.loads(dry.stdout)["items"]}
    assert "clear_review_rejected_at" in items["T-CLEAR"]["recommended_actions"]
    assert items["T-HOLD"]["recommended_actions"] == []
    assert items["T-HOLD"]["review_rejected_at"] == OLD

    result = _invoke(
        path, "--apply", "--task-ids", "T-CLEAR,T-HOLD", "--json")
    assert result.exit_code == 0, result.output

    check = db.open_conn(str(path))
    try:
        assert check.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-CLEAR'"
        ).fetchone()[0] is None
        assert check.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-HOLD'"
        ).fetchone()[0] == OLD
        audits = {row["action"]: row for row in _audit_rows(check, "T-CLEAR")}
        assert "migration.clear_review_rejected_at" in audits
        payload = json.loads(
            audits["migration.clear_review_rejected_at"]["payload_json"])
        assert payload["before"]["review_rejected_at"] == OLD
        assert payload["after"]["review_rejected_at"] is None
        assert _audit_rows(check, "T-HOLD") == []
    finally:
        check.close()


def _routed_feedback_audit(conn, tid: str, run_id: str) -> None:
    conn.execute(
        "INSERT INTO audit (role_slug, task_id, action, payload_json, created_at) "
        "VALUES ('human', ?, 'review.feedback_routed', ?, ?)",
        (tid, json.dumps({
            "mode": "slice_session",
            "reply_run_id": run_id,
            "rejected_at": OLD,
        }), RECENT))


def _reply_run(conn, rid: str, tid: str, *, status: str,
               ended_at: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, ended_at) "
        "VALUES (?, 'analyst', ?, ?, ?, ?)",
        (rid, tid, status, OLD, ended_at))


def test_routed_feedback_completion_clears_review_rejected_at(tmp_path):
    """v1.87.7: routed slice feedback converges on its completed reply run."""
    path, conn = _connect(tmp_path)
    _task(conn, "T-FB", review_rejected_at=OLD, issue_board_enabled=0)
    # Workflow finished before the rejection: legacy convergence would hold.
    _workflow(conn, "W-FB", "T-FB", status="done",
              finished_at=BEFORE_REJECTION)
    _reply_run(conn, "R-FB", "T-FB", status="completed", ended_at=RECENT)
    _routed_feedback_audit(conn, "T-FB", "R-FB")

    # Still-active routed feedback holds even if a workflow finished earlier.
    _task(conn, "T-FB-HOLD", review_rejected_at=OLD, issue_board_enabled=0)
    _workflow(conn, "W-FB-HOLD", "T-FB-HOLD", status="done",
              finished_at=BEFORE_REJECTION)
    _reply_run(conn, "R-FB-HOLD", "T-FB-HOLD", status="running")
    _routed_feedback_audit(conn, "T-FB-HOLD", "R-FB-HOLD")
    conn.commit()
    conn.close()

    dry = _invoke(path, "--json")
    assert dry.exit_code == 0, dry.output
    items = {i["task_id"]: i for i in json.loads(dry.stdout)["items"]}
    assert "clear_review_rejected_at" in items["T-FB"]["recommended_actions"]
    assert "clear_review_rejected_at" not in (
        items["T-FB-HOLD"]["recommended_actions"])

    result = _invoke(
        path, "--apply", "--task-ids", "T-FB,T-FB-HOLD", "--json")
    assert result.exit_code == 0, result.output
    check = db.open_conn(str(path))
    try:
        assert check.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-FB'"
        ).fetchone()[0] is None
        assert check.execute(
            "SELECT review_rejected_at FROM tasks WHERE id='T-FB-HOLD'"
        ).fetchone()[0] == OLD
    finally:
        check.close()


def test_closing_rejected_stuck_task_clears_review_rejected_at(tmp_path):
    """Closing must clear the rejection flag so later dry-runs converge."""
    path, conn = _connect(tmp_path)
    _task(conn, "T-REJ", review_rejected_at=OLD)
    _workflow(conn, "W-REJ", "T-REJ", status="terminated",
              termination_reason="reconcile_stale")
    conn.commit()
    conn.close()

    dry = _invoke(path, "--json")
    assert dry.exit_code == 0, dry.output
    item = {i["task_id"]: i for i in json.loads(dry.stdout)["items"]}["T-REJ"]
    assert item["review_rejected_at"] == OLD
    assert "close_task" in item["recommended_actions"]

    result = _invoke(path, "--apply", "--task-id", "T-REJ", "--json")
    assert result.exit_code == 0, result.output

    check = db.open_conn(str(path))
    try:
        row = check.execute(
            "SELECT status, review_rejected_at FROM tasks WHERE id='T-REJ'"
        ).fetchone()
        assert row["status"] == "closed"
        assert row["review_rejected_at"] is None
    finally:
        check.close()

    # Converged: the next dry-run no longer surfaces the closed task.
    again = _invoke(path, "--json")
    assert again.exit_code == 0, again.output
    assert "T-REJ" not in {
        i["task_id"] for i in json.loads(again.stdout)["items"]}


def test_closed_task_stays_recoverable_via_reopen(tmp_path):
    from anvil.services import tasks as tasks_service

    path, conn = _connect(tmp_path)
    _seed_stuck(conn)
    conn.commit()
    conn.close()

    result = _invoke(path, "--apply", "--task-id", "T-STUCK", "--json")
    assert result.exit_code == 0, result.output

    check = db.open_conn(str(path))
    try:
        reopened = tasks_service.reopen(check, "T-STUCK", "human")
        assert reopened["status"] == "todo"
        check.commit()
    finally:
        check.close()


def test_apply_unknown_task_id_fails_closed_without_writes(tmp_path):
    path, conn = _connect(tmp_path)
    _seed_stuck(conn)
    conn.commit()
    conn.close()

    result = _invoke(
        path, "--apply", "--task-id", "T-STUCK", "--task-id", "T-NOPE",
        "--json")

    assert result.exit_code == 2
    check = db.open_conn(str(path))
    try:
        assert check.execute(
            "SELECT status FROM tasks WHERE id='T-STUCK'").fetchone()[0] \
            == "in_progress"
        assert check.execute(
            "SELECT status FROM gate_packets WHERE id='P-STUCK'").fetchone()[0] \
            == "pending_human"
        assert _audit_rows(check) == []
    finally:
        check.close()


def test_apply_requires_a_whitelist(tmp_path):
    path, conn = _connect(tmp_path)
    _seed_stuck(conn)
    conn.commit()
    conn.close()

    result = _invoke(path, "--apply", "--json")

    assert result.exit_code == 2
    assert "whitelist" in result.output.lower() or "--task-id" in result.output
