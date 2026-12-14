"""Read-only runtime reconciliation report (#42)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import reconcile
from anvil.services import tasks as tasks_service

OLD = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
RECENT = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()


def _seed(conn) -> None:
    conn.execute(
        "INSERT INTO sessions (token, role_slug, created_at, expires_at) "
        "VALUES ('tok-old','worker',?,?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','worker','T1','running',?)", (OLD,))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W1','T1','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, session_id, "
        "runtime_id, status, created_at, updated_at, slice_key) "
        "VALUES ('worker','T1::slice::A','s1','rt-missing','idle',?,?,'A')",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO role_task_sessions (role_slug, task_key, session_id, "
        "runtime_id, status, created_at, updated_at, slice_id) "
        "VALUES ('worker','T1::slice::B','s2','rt-disabled','idle',?,?,'S2')",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO runtimes (id, display_name, executable_path, enabled) "
        "VALUES ('rt-disabled','Off','/bin/false',0)")
    conn.commit()


def test_report_finds_all_reconciliation_issues(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed(conn)
        before = {
            "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
            "runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "workflows": conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0],
            "sessions_slots": conn.execute(
                "SELECT COUNT(*) FROM role_task_sessions").fetchone()[0],
        }
        result = reconcile.report(conn)
        assert result["counts"] == {
            "expired_role_tokens": 1,
            "stale_runs": 1,
            "stale_workflows": 1,
            "missing_or_disabled_runtimes": 2,
            "legacy_context_slots": 1,
            "state_drift": 0,
        }
        assert result["ok"] is False
        assert result["expired_role_tokens"][0]["role_slug"] == "worker"
        assert result["stale_runs"][0]["run_id"] == "R1"
        assert result["stale_workflows"][0]["workflow_id"] == "W1"
        assert {r["runtime_id"] for r in result["missing_or_disabled_runtimes"]} == {
            "rt-missing", "rt-disabled"}
        after = {
            "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
            "runs": conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "workflows": conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0],
            "sessions_slots": conn.execute(
                "SELECT COUNT(*) FROM role_task_sessions").fetchone()[0],
        }
        assert after == before
    finally:
        conn.close()


def test_clean_database_reports_ok(tmp_path):
    conn = connect(str(tmp_path / "clean.db"))
    try:
        result = reconcile.report(conn)
        assert result["ok"] is True
        assert all(v == 0 for v in result["counts"].values())
    finally:
        conn.close()


def _seed_run(conn, run_id: str, status: str, *,
              suspend_kind: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, suspend_kind) "
        "VALUES (?, 'worker', 'T1', ?, ?, ?)",
        (run_id, status, OLD, suspend_kind))
    conn.commit()


def _status(conn, run_id: str) -> str:
    return conn.execute(
        "SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]


def test_report_excludes_waiting_human_suspended_runs(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R-running", "running")
        _seed_run(conn, "R-waiting", "suspended", suspend_kind="waiting_human")
        _seed_run(conn, "R-idle", "suspended", suspend_kind="idle")

        result = reconcile.report(conn)

        assert {r["run_id"] for r in result["stale_runs"]} == {
            "R-idle", "R-running"}
        assert result["counts"]["stale_runs"] == 2
    finally:
        conn.close()


def test_repair_skips_run_completed_after_report(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R1", "running")
        snapshot = reconcile.report(conn)
        assert snapshot["counts"]["stale_runs"] == 1

        # 报告之后 run 完成：修复必须重读并跳过，绝不能覆盖为 abandoned。
        conn.execute(
            "UPDATE runs SET status='completed', ended_at=? WHERE id='R1'", (OLD,))
        conn.commit()

        result = reconcile.repair(conn, "stale_runs", snapshot=snapshot)

        assert result["changed"] == 0
        assert _status(conn, "R1") == "completed"
    finally:
        conn.close()


def test_repair_skips_run_that_became_waiting_human_after_report(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R1", "running")
        snapshot = reconcile.report(conn)

        # 报告之后 run 挂起等待人工：状态已变化，且等待人工的行不得被放弃。
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='waiting_human' "
            "WHERE id='R1'")
        conn.commit()

        result = reconcile.repair(conn, "stale_runs", snapshot=snapshot)

        assert result["changed"] == 0
        assert _status(conn, "R1") == "suspended"
    finally:
        conn.close()


def test_repair_excludes_waiting_human_by_default(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R-waiting", "suspended", suspend_kind="waiting_human")

        result = reconcile.repair(conn, "stale_runs")

        assert result["changed"] == 0
        assert _status(conn, "R-waiting") == "suspended"
    finally:
        conn.close()


def test_repair_abandons_waiting_human_with_explicit_confirmation(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R-waiting", "suspended", suspend_kind="waiting_human")

        result = reconcile.repair(
            conn, "stale_runs", confirm_run_ids=["R-waiting"])

        assert result["changed"] == 1
        assert _status(conn, "R-waiting") == "abandoned"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# v1.70 P2-1 / #164: 状态漂移检测只读，修复仅 human 显式触发。
# ---------------------------------------------------------------------------

def _seed_task_run(conn, *, task_id="T-DRIFT", task_status="in_review",
                   run_id="R-DRIFT", run_status="running", assignee="worker",
                   role="worker") -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,'[]','[]',?,?)",
        (task_id, "t", task_status, assignee, OLD, OLD))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES (?,?,?,?,?)",
        (run_id, role, task_id, run_status, OLD))
    conn.commit()


class _FakeOrch:
    """记录 pump/resume，并模拟图把 run 推进到下一状态。"""

    def __init__(self, db_path):
        self.db_path = db_path
        self.pumps: list[tuple[str, str]] = []
        self.reviews: list[tuple[str, bool]] = []

    def _set(self, run_id, status):
        import sqlite3

        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "UPDATE runs SET status=? WHERE id=?", (status, run_id))
            conn.commit()
        finally:
            conn.close()

    def pump(self, db_path, run_id, event, payload):
        self.pumps.append((run_id, event))
        self._set(run_id, "reviewing")

    def resume_review(self, db_path, run_id, approve):
        self.reviews.append((run_id, approve))
        self._set(run_id, "completed" if approve else "running")
        return True


def _snapshot(conn) -> dict:
    return {
        "tasks": [tuple(r) for r in conn.execute(
            "SELECT id, status FROM tasks ORDER BY id")],
        "runs": [tuple(r) for r in conn.execute(
            "SELECT id, status, ended_at FROM runs ORDER BY id")],
        "audit": conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0],
    }


def test_state_drift_report_is_read_only(tmp_path):
    """报告能发现真实漂移，且不修改任何行（稳态对账只读）。"""
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_task_run(conn)
        before = _snapshot(conn)
        result = reconcile.report(conn)
        assert result["counts"]["state_drift"] == 1
        assert result["state_drift"][0]["kind"] == "task_in_review_run_open"
        assert result["state_drift"][0]["run_id"] == "R-DRIFT"
        assert result["ok"] is False
        assert _snapshot(conn) == before, "报告不得修改任何行"
    finally:
        conn.close()


def test_state_drift_ignores_non_owner_run(tmp_path):
    """同一任务的协作角色 run 不代表任务状态，不计入漂移。"""
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_task_run(conn, assignee="lead", role="worker")
        assert reconcile.report(conn)["counts"]["state_drift"] == 0
    finally:
        conn.close()


def test_state_drift_repair_requires_orchestrator(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_task_run(conn)
        try:
            reconcile.repair(conn, "state_drift")
        except ValueError as exc:
            assert "orchestrator" in str(exc)
        else:  # pragma: no cover - 明确失败
            raise AssertionError("state_drift repair must require orchestrator")
        assert _status(conn, "R-DRIFT") == "running"
    finally:
        conn.close()


def test_state_drift_repair_pumps_owner_run(tmp_path):
    """显式 human 修复推进图，漂移消失；审计记录一次 repair。"""
    db_path = str(tmp_path / "r.db")
    conn = connect(db_path)
    try:
        _seed_task_run(conn)
        orch = _FakeOrch(db_path)
        result = reconcile.repair(
            conn, "state_drift", orchestrator=orch, db_path=db_path)

        assert result["changed"] == 1
        assert orch.pumps == [("R-DRIFT", "submit")]
        assert result["after"]["counts"]["state_drift"] == 0
        audit = conn.execute(
            "SELECT COUNT(*) FROM audit WHERE action='reconcile.repair'"
        ).fetchone()[0]
        assert audit == 1
    finally:
        conn.close()


def test_state_drift_repair_skips_rows_changed_after_report(tmp_path):
    """报告后状态已变化的行不会被再次 pump/覆盖。"""
    db_path = str(tmp_path / "r.db")
    conn = connect(db_path)
    try:
        _seed_task_run(conn)
        snapshot = reconcile.report(conn)
        conn.execute("UPDATE runs SET status='completed' WHERE id='R-DRIFT'")
        conn.commit()

        orch = _FakeOrch(db_path)
        result = reconcile.repair(
            conn, "state_drift", snapshot=snapshot,
            orchestrator=orch, db_path=db_path)

        assert result["changed"] == 0
        assert orch.pumps == []
        assert _status(conn, "R-DRIFT") == "completed"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# v1.81 fix: waiting-human workflows are HITL waits, not stale.
# ---------------------------------------------------------------------------

def _seed_workflow(conn, *, wid="W1", task_id="T1", task_status="in_progress",
                   archived_at=None) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, archived_at, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,'[]','[]',?,?)",
        (task_id, "t", task_status, archived_at, OLD, OLD))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,'{}','running',?,?)",
        (wid, task_id, OLD, OLD))
    conn.commit()


def _seed_pending_decision(conn, *, wid="W1", task_id="T1", did="D1",
                           slice_id="S1") -> None:
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES (?,?,?,1,?,'[]','pending',?)",
        (did, task_id, wid, slice_id, OLD))
    conn.commit()


def _workflow_status(conn, wid="W1") -> str:
    return conn.execute(
        "SELECT status FROM workflows WHERE id=?", (wid,)).fetchone()[0]


def test_report_excludes_workflow_waiting_on_pending_decision(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_pending_decision(conn)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
        included = reconcile.report(conn, include_waiting_human=True)
        assert included["counts"]["stale_workflows"] == 1
    finally:
        conn.close()


def test_report_excludes_workflow_with_suspended_waiting_human_run(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "suspend_kind, workflow_id) VALUES "
            "('R-wait','worker','T1','suspended',?,'waiting_human','W1')", (OLD,))
        conn.commit()

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
    finally:
        conn.close()


def test_report_excludes_workflow_with_legacy_human_mention(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "workflow_id, step_id) VALUES "
            "('R-legacy','worker','T1','running',?,'W1','S1')", (OLD,))
        conn.commit()
        tasks_service.mention(
            conn, "T1", "worker", "human", "请确认",
            step_id="S1", run_id="R-legacy", need_reply=True)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
    finally:
        conn.close()


def test_report_does_not_exempt_finished_task(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn, task_status="done")
        _seed_pending_decision(conn)
        assert reconcile.report(conn)["counts"]["stale_workflows"] == 1
    finally:
        conn.close()


def test_report_does_not_exempt_archived_task(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn, archived_at=OLD)
        _seed_pending_decision(conn)
        assert reconcile.report(conn)["counts"]["stale_workflows"] == 1
    finally:
        conn.close()


def test_repair_stale_workflows_skips_waiting_human_by_default(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_pending_decision(conn)

        result = reconcile.repair(conn, "stale_workflows")

        assert result["changed"] == 0
        assert _workflow_status(conn) == "running"
        assert conn.execute(
            "SELECT state FROM decision_requests WHERE id='D1'"
        ).fetchone()[0] == "pending"
    finally:
        conn.close()


def test_repair_stale_workflows_terminates_with_explicit_confirmation(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_pending_decision(conn)

        result = reconcile.repair(
            conn, "stale_workflows", confirm_workflow_ids=["W1"])

        assert result["changed"] == 1
        assert _workflow_status(conn) == "terminated"
        assert conn.execute(
            "SELECT state FROM decision_requests WHERE id='D1'"
        ).fetchone()[0] == "cancelled"
    finally:
        conn.close()


def test_repair_stale_workflows_skips_waiting_added_after_report(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        snapshot = reconcile.report(conn)
        assert snapshot["counts"]["stale_workflows"] == 1

        _seed_pending_decision(conn)
        result = reconcile.repair(conn, "stale_workflows", snapshot=snapshot)

        assert result["changed"] == 0
        assert _workflow_status(conn) == "running"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Ticket #288: pending_human packets / submitted decision+gate steps are HITL
# waits, not stale; staleness uses the latest real workflow/step/run activity.
# ---------------------------------------------------------------------------

def _seed_step(conn, *, wid="W1", step_id="S1", status="running", gate=0,
               kind="task", updated_at=OLD) -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, gate, kind, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (wid, step_id, "step", "dev", status, gate, kind, updated_at))
    conn.commit()


def _seed_packet(conn, *, pid="P1", wid="W1", task_id="T1", step_id="S1",
                 status="pending_human") -> None:
    conn.execute(
        "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
        "step_id, kind, status, authority, question, created_at) "
        "VALUES (?,?,?,1,?,'decision',?,'human','q?',?)",
        (pid, task_id, wid, step_id, status, OLD))
    conn.commit()


def _packet_status(conn, pid="P1") -> str:
    return conn.execute(
        "SELECT status FROM gate_packets WHERE id=?", (pid,)).fetchone()[0]


def test_report_excludes_workflow_waiting_on_pending_decision_packet(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_step(conn, status="running", kind="decision")
        _seed_packet(conn)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
        included = reconcile.report(conn, include_waiting_human=True)
        assert included["counts"]["stale_workflows"] == 1
    finally:
        conn.close()


def test_report_excludes_submitted_decision_step_with_pending_packet(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_step(conn, status="submitted", kind="decision")
        _seed_packet(conn)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
    finally:
        conn.close()


def test_report_excludes_workflow_with_submitted_gate_step(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_step(conn, status="submitted", gate=1)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# #409 / spec #404 review: reconcile stays workflow-scoped. BoardFacts owns
# "is this issue board waiting on a human" for the inbox and human_wait, while
# reconcile keeps the workflow-scoped RECONCILE_SIGNALS subset (ADR-0015):
# S7 deliberately does not exempt a trailing workflow. Task-activity filtering
# still agrees across inbox, human_wait and reconcile.
# ---------------------------------------------------------------------------

def _seed_board(conn, *, task_id="T1", status="completed") -> None:
    conn.execute(
        "INSERT INTO task_finding_boards (task_id, status, created_at, "
        "updated_at, completed_at) VALUES (?,?,?,?,?)",
        (task_id, status, OLD, OLD, OLD if status == "completed" else None))
    conn.commit()


def _seed_finding(conn, fid="F1", *, task_id="T1", status="submitted",
                  severity="high", risk_type="injection") -> None:
    conn.execute(
        "INSERT INTO task_findings (id, task_id, author_role, status, "
        "severity, risk_type, created_at, updated_at) "
        "VALUES (?,?,'reviewer',?,?,?,?,?)",
        (fid, task_id, status, severity, risk_type, OLD, OLD))
    conn.commit()


def test_workflow_waiting_human_keeps_reconcile_workflow_signals(tmp_path):
    """Board-only waits are not in RECONCILE_SIGNALS; workflow waits still are."""
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_board(conn)
        _seed_finding(conn)
        assert reconcile._workflow_waiting_human(conn, "W1", "T1") is False

        _seed_step(conn, status="running", kind="decision")
        _seed_packet(conn)
        assert reconcile._workflow_waiting_human(conn, "W1", "T1") is True
    finally:
        conn.close()


@pytest.mark.parametrize("board_status,findings", [
    pytest.param("completed", [("submitted", "high")], id="waiting-board"),
    pytest.param("completed",
                 [("submitted", "high"), ("changes_requested", "high")],
                 id="changes-requested"),
    pytest.param("completed", [("submitted", "low")], id="non-gating"),
    pytest.param("in_progress", [("submitted", "high")], id="reopened-board"),
    pytest.param(None, [("submitted", "high")], id="legacy-boardless"),
])
def test_report_board_wait_does_not_exempt_stale_workflow(
        tmp_path, board_status, findings):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        if board_status is not None:
            _seed_board(conn, status=board_status)
        for index, (status, severity) in enumerate(findings):
            _seed_finding(conn, f"F{index}", status=status, severity=severity)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 1
        assert reconcile.report(
            conn, include_waiting_human=True)["counts"]["stale_workflows"] == 1
    finally:
        conn.close()


def test_repair_stale_workflows_terminates_board_wait_workflow_by_default(
        tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_board(conn)
        _seed_finding(conn)

        result = reconcile.repair(conn, "stale_workflows")

        assert result["changed"] == 1
        assert _workflow_status(conn) == "terminated"
    finally:
        conn.close()


TASK_ACTIVITY_CASES = [
    pytest.param("in_progress", None, True, id="in_progress"),
    pytest.param("in_review", None, True, id="in_review"),
    pytest.param("done", None, False, id="done"),
    pytest.param("closed", None, False, id="closed"),
    pytest.param("in_progress", OLD, False, id="archived"),
]


@pytest.mark.parametrize(
    "task_status,archived_at,expected_awaiting", TASK_ACTIVITY_CASES)
def test_task_activity_filtering_agrees_across_inbox_human_wait_and_reconcile(
        tmp_path, task_status, archived_at, expected_awaiting):
    from anvil.services import human_wait
    from tests.inbox_support import collect_inbox

    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn, task_status=task_status, archived_at=archived_at)
        _seed_step(conn, status="submitted", gate=1)
        _seed_board(conn)
        _seed_finding(conn)

        items = collect_inbox(conn)["items"]
        board_cards = [i for i in items if i["kind"] == "finding_board"]
        assert [i["task_id"] for i in board_cards] == (
            ["T1"] if task_status == "in_review" and not archived_at else [])
        task_row = dict(conn.execute(
            "SELECT id, title, status, archived_at FROM tasks WHERE id='T1'"
        ).fetchone())
        assert human_wait.task_awaiting_human(
            conn, task_row, require_in_progress=False).awaiting is (
                expected_awaiting)
        assert reconcile._workflow_waiting_human(
            conn, "W1", "T1") is expected_awaiting
    finally:
        conn.close()


def test_repair_does_not_terminate_workflow_waiting_on_pending_packet(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_step(conn, status="submitted", kind="decision")
        _seed_packet(conn)

        result = reconcile.repair(conn, "stale_workflows")

        assert result["changed"] == 0
        assert _workflow_status(conn) == "running"
        assert _packet_status(conn) == "pending_human"
    finally:
        conn.close()


def test_report_uses_recent_step_activity_for_staleness(tmp_path):
    """An old workflow row with a recently updated step is still live."""
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)                      # workflow row is OLD
        _seed_step(conn, status="running", updated_at=RECENT)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
    finally:
        conn.close()


def test_report_uses_recent_run_activity_for_staleness(tmp_path):
    """An old workflow row with a recently started run is still live."""
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)                      # workflow row is OLD
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, workflow_id, status, "
            "started_at) VALUES ('R-recent','dev','T1','W1','running',?)",
            (RECENT,))
        conn.commit()

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 0
    finally:
        conn.close()


def test_report_still_flags_workflow_with_only_old_activity(tmp_path):
    """Existing behaviour: genuinely idle workflows stay stale."""
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_step(conn, status="running", updated_at=OLD)

        assert reconcile.report(conn)["counts"]["stale_workflows"] == 1
    finally:
        conn.close()


def test_terminate_running_workflow_returns_false_for_terminal_workflow(tmp_path):
    from anvil.services import workflow as workflow_service

    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        conn.execute("UPDATE workflows SET status='terminated' WHERE id='W1'")
        conn.commit()
        assert workflow_service._terminate_running_workflow(
            conn, "W1", "reconcile_stale", OLD) is False
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# H7: state self-heal -- safe classes are repaired and audited; risky classes
# become l3_ops governance todos and are never advanced automatically.
# ---------------------------------------------------------------------------

import json as _json


def _repair_payloads(conn) -> list[dict]:
    return [
        _json.loads(r["payload_json"]) for r in conn.execute(
            "SELECT payload_json FROM audit WHERE action='reconcile.repair' "
            "ORDER BY id").fetchall()
    ]


def _task(conn, task_id: str, status: str = "in_progress") -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES (?,?,?,'[]','[]',?,?)",
        (task_id, "t", status, OLD, OLD))


def test_self_heal_repairs_orphan_runs_for_terminal_or_missing_task(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _task(conn, "T-done", "done")
        _task(conn, "T-open", "in_progress")
        _seed_run(conn, "R-done", "running")
        conn.execute("UPDATE runs SET task_id='T-done' WHERE id='R-done'")
        _seed_run(conn, "R-missing", "suspended")
        conn.execute("UPDATE runs SET task_id='T-gone' WHERE id='R-missing'")
        _seed_run(conn, "R-live", "running")
        conn.execute("UPDATE runs SET task_id='T-open' WHERE id='R-live'")
        _seed_run(conn, "R-finished", "completed")
        conn.execute("UPDATE runs SET task_id='T-done' WHERE id='R-finished'")
        conn.commit()

        result = reconcile.self_heal(conn)

        assert _status(conn, "R-done") == "completed"
        assert _status(conn, "R-missing") == "abandoned"
        assert _status(conn, "R-live") == "running"
        assert _status(conn, "R-finished") == "completed"
        assert result["repaired"] == 2
        payloads = _repair_payloads(conn)
        assert {p["action"] for p in payloads} == {"orphan_run"}
        assert {p["object_id"] for p in payloads} == {"R-done", "R-missing"}
        assert all(p["outcome"] == "repaired" for p in payloads)
    finally:
        conn.close()


def _seed_lease(conn, *, lease_id="L1", wid="W1", step_id="S1",
                status="active", expires_at=OLD) -> None:
    conn.execute(
        "INSERT INTO leases (id, resource_type, resource_key, holder_type, "
        "holder, fence, status, acquired_at, renewed_at, expires_at) "
        "VALUES (?, 'step', ?, 'role', 'dev', 1, ?, ?, ?, ?)",
        (lease_id, f"{wid}:{step_id}", status, OLD, OLD, expires_at))


def test_self_heal_expires_leases_only_on_non_running_steps(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_step(conn, status="submitted")
        _seed_step(conn, step_id="S2", status="running")
        _seed_lease(conn, step_id="S1")
        _seed_lease(conn, lease_id="L2", step_id="S2")
        conn.execute(
            "UPDATE workflow_steps SET lease_id='L1', fence_token=1 "
            "WHERE workflow_id='W1' AND step_id='S1'")
        conn.execute(
            "UPDATE workflow_steps SET lease_id='L2', fence_token=1 "
            "WHERE workflow_id='W1' AND step_id='S2'")
        conn.commit()

        result = reconcile.self_heal(conn)

        assert conn.execute(
            "SELECT status FROM leases WHERE id='L1'").fetchone()[0] == "expired"
        step = conn.execute(
            "SELECT lease_id, fence_token FROM workflow_steps "
            "WHERE workflow_id='W1' AND step_id='S1'").fetchone()
        assert step["lease_id"] is None and step["fence_token"] == 0
        # A running step keeps its live/expired lease for the watchdog/reaper.
        assert conn.execute(
            "SELECT status FROM leases WHERE id='L2'").fetchone()[0] == "active"
        assert result["by_class"]["expired_lease"] == 1
        assert {p["action"] for p in _repair_payloads(conn)} == {"expired_lease"}
    finally:
        conn.close()


def test_self_heal_resets_step_bound_to_terminal_or_missing_run(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        _seed_step(conn, status="running")
        _seed_step(conn, step_id="S2", status="running")
        _seed_step(conn, step_id="S3", status="running")
        _seed_run(conn, "R-finished", "completed")
        _seed_run(conn, "R-live", "running")
        conn.execute("UPDATE workflow_steps SET run_id='R-missing' "
                     "WHERE workflow_id='W1' AND step_id='S1'")
        conn.execute("UPDATE workflow_steps SET run_id='R-finished' "
                     "WHERE workflow_id='W1' AND step_id='S2'")
        conn.execute("UPDATE workflow_steps SET run_id='R-live' "
                     "WHERE workflow_id='W1' AND step_id='S3'")
        conn.commit()

        result = reconcile.self_heal(conn)

        for step_id in ("S1", "S2"):
            step = conn.execute(
                "SELECT status, run_id FROM workflow_steps "
                "WHERE workflow_id='W1' AND step_id=?", (step_id,)).fetchone()
            assert step["status"] == "pending", step_id
            assert step["run_id"] is None, step_id
        live = conn.execute(
            "SELECT status, run_id FROM workflow_steps "
            "WHERE workflow_id='W1' AND step_id='S3'").fetchone()
        assert live["status"] == "running" and live["run_id"] == "R-live"
        assert result["by_class"]["step_run_binding"] == 2
        payloads = [p for p in _repair_payloads(conn)
                    if p["action"] == "step_run_binding"]
        assert {p["object_id"] for p in payloads} == {"W1:S1", "W1:S2"}
    finally:
        conn.close()


def test_self_heal_removes_expired_role_tokens_only(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, created_at, expires_at) "
            "VALUES ('tok-old','worker',?,?)", (OLD, OLD))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, created_at, expires_at) "
            "VALUES ('tok-human','human',?,?)", (OLD, OLD))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, created_at, expires_at) "
            "VALUES ('tok-live','worker',?,NULL)", (OLD,))
        conn.commit()

        result = reconcile.self_heal(conn)

        tokens = {r[0] for r in conn.execute(
            "SELECT token FROM sessions").fetchall()}
        assert tokens == {"tok-human", "tok-live"}
        assert result["by_class"]["expired_tokens"] == 1
        assert [p["action"] for p in _repair_payloads(conn)] == ["expired_tokens"]
    finally:
        conn.close()


def _l3_ops(conn) -> list:
    from anvil.services import human_todos

    return human_todos.list_open(conn, kinds=["l3_ops"])


def test_self_heal_routes_state_drift_to_l3_ops_without_pumping(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_task_run(conn)  # task in_review + owner run running
        conn.commit()

        result = reconcile.self_heal(conn)

        assert _status(conn, "R-DRIFT") == "running", "drift needs a graph pump"
        todos = _l3_ops(conn)
        assert len(todos) == 1
        assert (todos[0].object_type, todos[0].object_id,
                todos[0].action) == ("run", "R-DRIFT", "repair")
        assert todos[0].kind.value == "l3_ops"
        assert result["ops"]["state_drift"] == 1
        assert result["ops_created"] == 1
    finally:
        conn.close()


def test_self_heal_never_advances_waiting_human_run(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _task(conn, "T1", "in_progress")
        _seed_run(conn, "R-wait", "suspended", suspend_kind="waiting_human")
        conn.commit()

        result = reconcile.self_heal(conn)

        assert _status(conn, "R-wait") == "suspended"
        todos = _l3_ops(conn)
        assert [(t.object_type, t.object_id) for t in todos] == [
            ("run", "R-wait")]
        assert result["ops"]["waiting_human"] == 1
        assert result["by_class"]["orphan_run"] == 0
    finally:
        conn.close()


def test_self_heal_routes_session_runtime_anomaly_to_l3_ops(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_workflow(conn)
        conn.execute(
            "INSERT INTO role_task_sessions (role_slug, task_key, task_id, "
            "session_id, runtime_id, status, created_at, updated_at) "
            "VALUES ('dev','T1::slice::A','T1','s1','rt-gone','idle',?,?)",
            (OLD, OLD))
        conn.commit()

        result = reconcile.self_heal(conn)

        todos = _l3_ops(conn)
        assert [(t.object_type, t.object_id) for t in todos] == [
            ("workflow", "W1")]
        assert todos[0].context["action"] == "session_anomaly"
        assert result["ops"]["session_anomaly"] == 1
    finally:
        conn.close()


def test_self_heal_is_capped_and_idempotent(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        for i in range(3):
            _seed_run(conn, f"R{i}", "running")
            conn.execute("UPDATE runs SET task_id=? WHERE id=?",
                         (f"T-gone-{i}", f"R{i}"))
        conn.commit()

        first = reconcile.self_heal(conn, limit=1)
        assert first["repaired"] == 1
        assert first["capped"] is True

        second = reconcile.self_heal(conn, limit=1)
        assert second["repaired"] == 1
        third = reconcile.self_heal(conn, limit=5)
        assert third["repaired"] == 1
        assert {_status(conn, f"R{i}") for i in range(3)} == {"abandoned"}

        audits_before = len(_repair_payloads(conn))
        again = reconcile.self_heal(conn)
        assert again["repaired"] == 0
        assert len(_repair_payloads(conn)) == audits_before, "no duplicate audit"
    finally:
        conn.close()


def test_self_heal_l3_ops_are_idempotent(tmp_path):
    conn = connect(str(tmp_path / "r.db"))
    try:
        _task(conn, "T1", "in_progress")
        _seed_run(conn, "R-wait", "suspended", suspend_kind="waiting_human")
        conn.commit()

        first = reconcile.self_heal(conn)
        second = reconcile.self_heal(conn)

        assert first["ops_created"] == 1
        assert second["ops_created"] == 0
        assert len(_l3_ops(conn)) == 1
        assert _status(conn, "R-wait") == "suspended"
    finally:
        conn.close()


def test_self_heal_escalates_repeated_repair_failure_to_l3_ops(
        tmp_path, monkeypatch):
    from anvil.services import runs as runs_service

    conn = connect(str(tmp_path / "r.db"))
    try:
        _seed_run(conn, "R-stuck", "running")
        conn.execute("UPDATE runs SET task_id='T-gone' WHERE id='R-stuck'")
        conn.commit()
        monkeypatch.setattr(runs_service, "set_status", lambda *a, **k: False)

        first = reconcile.self_heal(conn)
        assert first["failures"] == 1
        assert first["ops"]["auto_repair_failed"] == 0
        assert _status(conn, "R-stuck") == "running"

        second = reconcile.self_heal(conn)
        assert second["failures"] == 1
        assert second["ops"]["auto_repair_failed"] == 1
        todos = _l3_ops(conn)
        assert [(t.object_type, t.object_id) for t in todos] == [
            ("run", "R-stuck")]
        assert todos[0].context["action"] == "auto_repair_failed"

        failures = [p for p in _repair_payloads(conn)
                    if p["outcome"] == "failed"]
        assert len(failures) == 2

        # Once the threshold is reached the object is no longer retried.
        tercero = reconcile.self_heal(conn)
        assert tercero["failures"] == 0
        assert tercero["ops_created"] == 0
        assert len([p for p in _repair_payloads(conn)
                    if p["outcome"] == "failed"]) == 2
        assert _status(conn, "R-stuck") == "running"
        assert len(_l3_ops(conn)) == 1
    finally:
        conn.close()
