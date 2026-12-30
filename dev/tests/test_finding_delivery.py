"""A review transition asks one current owner once, even after a restart."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
from unittest.mock import Mock

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import finding_delivery, findings, mentions, roles
from anvil.util import ConflictError
from tests.test_findings_correction import _finding, _task


@pytest.fixture
def db(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)
    from anvil.services import daemon
    monkeypatch.setattr(daemon, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "reviews.db"))
    roles.create(conn, slug="author", display_name="Author", definition={
        "runtime": {"id": "claude-code"}, "workspace": {"repos": []}})
    _task(conn, status="in_review")
    _finding(conn, title="数据口径待核对")
    yield conn
    conn.close()


def _return(db):
    return findings.request_changes(db, "T1", "F1", "human", "请核对统计周期")


def _deliveries(db):
    return db.execute("SELECT * FROM mention_deliveries WHERE task_id='T1'").fetchall()


def _runs(db):
    return db.execute("SELECT * FROM runs WHERE task_id='T1'").fetchall()


@pytest.mark.parametrize("contest", [False, True])
def test_rework_retry_enqueues_once(db, contest):
    def send():
        if contest:
            return findings.contest_finding(db, "T1", "F1", "reviewer", "请核对统计周期")
        return _return(db)

    assert send()["version"] == send()["version"] == 2
    with pytest.raises(ConflictError):
        findings.request_changes(db, "T1", "F1", "human", "这是不同的问题")
    [delivery] = _deliveries(db)
    assert (delivery["role_slug"], delivery["state"]) == ("author", "pending")
    assert not _runs(db)
    assert db.execute(
        "SELECT COUNT(*) FROM audit WHERE action IN ('finding.request_changes',"
        "'finding.contest')").fetchone()[0] == 1


def test_simultaneous_retries_share_one_outbox_record(db, tmp_path):
    barrier = threading.Barrier(2)

    def request(_):
        c = connect(str(tmp_path / "reviews.db"))
        try:
            barrier.wait(timeout=15)
            return _return(c)["version"]
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(request, range(2))) == [2, 2]
    assert len(_deliveries(db)) == 1


def test_rollback_if_queue_unavailable(db, monkeypatch):
    monkeypatch.setattr(finding_delivery, "enqueue", Mock(side_effect=RuntimeError("failed")))
    with pytest.raises(RuntimeError):
        _return(db)
    assert db.execute("SELECT status FROM task_findings WHERE id='F1'").fetchone()[0] == "submitted"
    assert db.execute("SELECT status FROM tasks WHERE id='T1'").fetchone()[0] == "in_review"
    assert not _deliveries(db)


def test_replay_with_transient_failure_reuses_run_after_restart(db, tmp_path):
    _return(db)
    orchestrator = Mock()
    orchestrator.pump.side_effect = RuntimeError("transient")
    assert mentions.process_due(db, orchestrator=orchestrator)["retried"] == 1
    [delivery] = _deliveries(db)
    [run] = _runs(db)
    assert delivery["wake_ref"] == run["id"]
    assert run["prompt"].startswith("[anvil:findings]")
    assert not run["step_id"] and not run["cycle_key"]
    orchestrator.pump.side_effect = None
    other = connect(str(tmp_path / "reviews.db"))
    try:
        due = delivery["next_attempt_at"]
        assert mentions.process_due(other, now=due, orchestrator=orchestrator)["woken"] == 1
        assert mentions.process_due(other, now=due, orchestrator=orchestrator)["attempted"] == 0
        assert [r["id"] for r in _runs(other)] == [run["id"]]
    finally:
        other.close()
    assert all(c.args[1] == run["id"] for c in orchestrator.pump.call_args_list)


def test_ordinary_review_is_task_reply_even_if_reviewer(db, monkeypatch):
    from anvil.services import quality_reviews

    current = Mock(return_value=True)
    monkeypatch.setattr(quality_reviews, "delivery_current", current)
    finding_delivery.enqueue(db, "T1", "human", "author", "请核对交付版本",
                             review_id="Q1", version=3)
    db.commit()
    assert mentions.process_due(db, orchestrator=Mock())["woken"] == 1
    current.assert_called_once_with(db, "T1", "Q1", "author", 3)
    [run] = _runs(db)
    assert (run["stage"], run["reply_scope"], run["run_kind"]) == ("reply", "task", "reply")
    assert run["message"] == "请核对交付版本"
    from anvil.services import context_preflight
    result = context_preflight.preflight_run(db, run["id"])
    assert result["ok"], result
    assert run["completion_policy"] == "turn"
    for key in ("source_context_address", "target_context_address", "handled_in_context_address"):
        assert json.loads(run[key])["task_id"] == "T1"
    assert not run["step_id"] and not run["cycle_key"]


def test_removed_reviewer_never_broadcasts(db):
    _return(db)
    db.execute("DELETE FROM task_reviewers WHERE role_slug='author'")
    db.commit()
    assert mentions.process_due(db, orchestrator=Mock())["undeliverable"] == 1
    assert mentions.process_due(db, orchestrator=Mock())["attempted"] == 0
    [delivery] = _deliveries(db)
    assert delivery["attempts"] == 1
    assert not _runs(db)
    assert db.execute(
        "SELECT COUNT(*) FROM human_todos WHERE source='mention_delivery'").fetchone()[0] == 1


def test_stale_request_is_suppressed_before_dispatch(db):
    _return(db)
    findings.resubmit_finding(db, "T1", "F1", "author")
    result = mentions.process_due(db, orchestrator=Mock())
    assert result["suppressed"] == 1
    assert not _runs(db)
    assert _deliveries(db)[0]["state"] == "suppressed"


def test_claim_does_not_create_a_second_run_if_pump_reenters(db):
    _return(db)
    pump = Mock()
    def observe(*args):
        assert mentions.process_due(db, orchestrator=pump)["attempted"] == 0
    pump.pump.side_effect = observe
    assert mentions.process_due(db, orchestrator=pump)["woken"] == 1
    assert len(_runs(db)) == 1
    assert pump.pump.call_count == 1


def test_missing_snapshot_fails_once_without_recreating_run(db, monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    _return(db)
    pump = Mock()
    assert mentions.process_due(db, orchestrator=pump)["undeliverable"] == 1
    assert mentions.process_due(db, orchestrator=pump)["attempted"] == 0
    assert _deliveries(db)[0]["last_error"] == "role_snapshot_unavailable"
    assert len(_runs(db)) == 1 and not pump.pump.called


def test_exhausted_pump_abandons_its_own_created_run(db, monkeypatch):
    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 1)
    _return(db)
    pump = Mock()
    pump.pump.side_effect = RuntimeError("offline")
    assert mentions.process_due(db, orchestrator=pump)["undeliverable"] == 1
    assert _runs(db)[0]["status"] == "abandoned"


def test_linked_issue_invalidates_old_publisher_delivery_and_reopens_analysis(db):
    from anvil.services import quality_reviews
    from anvil.util import now_iso

    roles.create(db, slug="analyst", display_name="Analyst", definition={
        "runtime": {"id": "claude-code"}, "workspace": {"repos": []}})
    for slug in ("author", "analyst"):
        db.execute("INSERT INTO task_assignees VALUES(?,?,?)", ("T1", slug, now_iso()))
    _return(db)
    review = quality_reviews.create(db, "T1", "human", {
        "title": "统计口径", "owner_role": "analyst", "scope": "当期数据",
        "mode": "specialist", "finding_id": "F1"})
    result = mentions.process_due(db, orchestrator=Mock())
    assert result["woken"] == 1 and result["suppressed"] == 1
    [review_run] = _runs(db)
    assert review_run["role_slug"] == "analyst" and review_run["stage"] == "reply"

    quality_reviews.act(db, "T1", review["id"], "analyst", "respond",
                        review["version"], "已核对上期与本期数据")
    assert mentions.process_due(db, orchestrator=Mock())["woken"] == 1
    publisher = next(r for r in _runs(db) if r["role_slug"] == "author")
    assert publisher["prompt"].startswith("[anvil:findings]")

    findings.resubmit_finding(db, "T1", "F1", "author")
    _return(db)
    pending = [r["role_slug"] for r in _deliveries(db) if r["state"] == "pending"]
    assert pending == ["analyst"]


def test_transfer_does_not_allow_publisher_to_contest_own_submission(db):
    from anvil.services import quality_reviews
    from anvil.util import now_iso

    roles.create(db, slug="reviewer", display_name="Reviewer", definition={
        "runtime": {"id": "claude-code"}, "workspace": {"repos": []}})
    for slug in ("author", "reviewer"):
        db.execute("INSERT INTO task_assignees VALUES(?,?,?)", ("T1", slug, now_iso()))
    _return(db)
    review = quality_reviews.create(db, "T1", "human", {
        "title": "统计口径", "owner_role": "author", "scope": "当期数据",
        "mode": "specialist", "publisher_role": "reviewer", "finding_id": "F1"})
    quality_reviews.act(db, "T1", review["id"], "author", "respond",
                        review["version"], "已核对")
    findings.resubmit_finding(db, "T1", "F1", "reviewer")
    with pytest.raises(ConflictError, match="提交人"):
        findings.contest_finding(db, "T1", "F1", "reviewer", "本人提交")


def test_created_run_reconciler_cannot_skip_outbox_backoff(db):
    from anvil.scheduler_phases.recovery import RecoveryPhases

    _return(db)
    pump = Mock()
    pump.pump.side_effect = RuntimeError("transient")
    assert mentions.process_due(db, orchestrator=pump)["retried"] == 1
    scheduler = Mock()
    RecoveryPhases._pump_created(scheduler, db)
    scheduler._pump.assert_not_called()
    findings.resubmit_finding(db, "T1", "F1", "author")
    due = _deliveries(db)[0]["next_attempt_at"]
    assert mentions.process_due(db, orchestrator=pump, now=due)["suppressed"] == 1
    [run] = _runs(db)
    assert run["status"] == "abandoned" and run["failure_class"] == "cancelled"


def test_failed_run_no_longer_recoverable_after_resolution(db, monkeypatch):
    from anvil.scheduler_phases.recovery import RecoveryPhases
    from anvil.services import runs
    from anvil.util import now_iso

    monkeypatch.setattr(config, "RUN_AUTO_RECOVER_ENABLED", True)
    _return(db)
    assert mentions.process_due(db, orchestrator=Mock())["woken"] == 1
    [run] = _runs(db)
    assert not finding_delivery.superseded(db, dict(run))
    runs.set_status(db, run["id"], "failed", failure_class="agent_error", ended_at=now_iso())
    findings.resubmit_finding(db, "T1", "F1", "author")
    assert finding_delivery.superseded(db, dict(run))
    scheduler = Mock()
    scheduler._run_recovery_cursor = ("", "")
    RecoveryPhases._recover_failed_runs(scheduler, db)
    [old] = _runs(db)
    assert old["recovery_exhausted"] == 1


def test_archival_stops_already_queued_work(db):
    _return(db)
    db.execute("UPDATE tasks SET archived_at=updated_at WHERE id='T1'")
    db.commit()
    assert mentions.process_due(db, orchestrator=Mock())["suppressed"] == 1
    assert not _runs(db)


def test_review_capacity_wait_rechecks_next_tick_without_spending_attempts(db, monkeypatch):
    from anvil.services import governance, runs

    monkeypatch.setattr(config, "SCHEDULER_INTERVAL", 5)
    monkeypatch.setattr(config, "MENTION_DELIVERY_DEFER_SECONDS", 300)
    governance.update_limits(db, max_parallel_system=1)
    busy = runs.create_run(db, "author", "T1")
    _return(db)
    orchestrator = Mock()
    now = "2026-02-01T00:00:00+00:00"
    assert mentions.process_due(db, now=now, orchestrator=orchestrator)["deferred"] == 1
    [row] = _deliveries(db)
    assert row["attempts"] == 0
    assert row["next_attempt_at"] == "2026-02-01T00:00:05+00:00"
    assert runs.set_status(db, busy["id"], "abandoned", from_statuses=("created",))
    assert mentions.process_due(
        db, now=row["next_attempt_at"], orchestrator=orchestrator)["woken"] == 1
    assert orchestrator.pump.call_count == 1
