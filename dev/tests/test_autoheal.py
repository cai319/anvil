"""v1.87.3 auto-heal regressions (P1-P9 Windows follow-up).

Covers:
* provider quota step failures schedule auto retry without consuming
  recovery_count, wait on task circuits (`task_circuit_open`), and resolve the
  step card once dispatched;
* runtime resume clears provider-paused step backoff and task/role circuits;
* stale provider escalation cards are reaped (dry-run + daily cap);
* provider-failed steps are auto-requeued once dispatch allows;
* idle step-less runs are abandoned after the consecutive suspend cap;
* failed-run auto recovery includes emptied abandoned runs and skips tagged
  intentional abandons;
* recovery actions carry recovery_reason in run.status_changed;
* lesson HITL cards stop emitting human_todo.updated every scheduler tick.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import autoheal
from anvil.services import blocker_escalation
from anvil.services import dispatch_policy as policy
from anvil.services import human_todos
from anvil.services import lesson_consolidation
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import runtime_quota
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.util import jloads, now_iso

RT = "rt-autoheal"


class _Orch:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def pump(self, db_path, run_id, event, payload=None):
        self.calls.append((run_id, event, dict(payload or {})))

    def resume_review(self, *a, **kw):
        return False


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for name in ("DATA_DIR", "AGENTS_DIR", "TASK_WORKSPACES_DIR", "SANDBOX_DIR"):
        if hasattr(config, name):
            monkeypatch.setattr(config, name, data / name.lower())
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_STEP_AUTO_RETRY_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_STEP_AUTO_RETRY_SECONDS", 0.0)
    monkeypatch.setattr(config, "DISPATCH_QUOTA_COOLDOWN_SECONDS", 0.0)
    monkeypatch.setattr(config, "AUTO_HEAL_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_HEAL_DAILY_LIMIT", 200)
    monkeypatch.setattr(config, "SUSPENDED_IDLE_MAX_SUSPENDS", 3)
    monkeypatch.setattr(config, "RUN_AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "RUN_AUTO_RECOVER_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "RUN_AUTO_RECOVER_MAX_AGE_SECONDS", 86400)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    db_path = str(tmp_path / "autoheal.db")
    conn = connect(db_path)
    roles_service.create(conn, slug="dev", display_name="Dev", definition={
        "runtime": {"id": RT},
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": []},
    })
    conn.commit()
    try:
        yield conn, db_path
    finally:
        conn.close()


def _task(conn, tid: str = "T1", **kw):
    kw.setdefault("title", tid)
    status = kw.pop("status", "in_progress")
    task = tasks_service.create(conn, id=tid, **kw)
    if status != "todo":
        conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, tid))
        conn.commit()
        task = tasks_service.get(conn, tid)
    return task


def _wf(conn, tid: str = "T1"):
    return wf_service.create_workflow(
        conn, tid, {"steps": [
            {"id": "S1", "title": "slice", "role": "dev"}]})


def _step(conn, wid: str):
    return dict(conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone())


def _running_step(conn, wid: str, *, run_id: str = "R1"):
    stamp = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "started_at) VALUES (?, 'dev', 'T1', 'running', ?, 'S1', ?)",
        (run_id, wid, stamp))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id=?, started_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (run_id, stamp, wid))
    conn.commit()


def _seed_task_circuit(conn, task_id: str = "T1", role: str = "dev"):
    stamp = datetime.now(timezone.utc)
    for i in range(3):
        at = (stamp - timedelta(minutes=i + 1)).isoformat()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "started_at, ended_at) VALUES (?,?,?,'failed','agent_exit_1',?,?)",
            (f"{task_id}-TC{i}", role, task_id, at, at))
    conn.commit()


# ---------------------------------------------------------------------------
# A6/P1: provider failure -> pending auto retry -> auto dispatch
# ---------------------------------------------------------------------------

def test_provider_failure_schedules_auto_retry_without_budget_and_dispatches(env):
    conn, db_path = env
    _task(conn)
    wf = _wf(conn)
    _running_step(conn, wf["id"])

    workflow_execution.fail_step(
        conn, wf["id"], "S1", "quota exhausted", "quota_exhausted",
        failure_class="quota_exhausted")

    step = _step(conn, wf["id"])
    assert step["status"] == "pending"
    assert step["failure_reason"] == "quota_exhausted"
    assert step["next_retry_at"]
    # Unified recovery budgets every retryable class uniformly (#470).
    assert step["recovery_count"] == 1
    card = conn.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchone()
    assert card is not None
    assert card["state"] == "open"
    ctx = json.loads(card["context"])
    assert ctx["workflow_id"] == wf["id"] and ctx["step_id"] == "S1"
    assert ctx["failure_class"] == "quota_exhausted"

    started: list[str] = []

    def starter(role, task_id, prompt, s):
        started.append(s["step_id"])
        return runs_service.create_run(
            conn, role, task_id, workflow_id=wf["id"], step_id=s["step_id"],
            origin="step", commit=False)

    result = wf_service.advance(conn, wf["id"], starter=starter)
    assert result["started"] == ["S1"]
    assert started == ["S1"]
    step = _step(conn, wf["id"])
    assert step["status"] == "running"
    assert step["recovery_count"] == 1
    # The step card is closed automatically once the retry is dispatched.
    assert human_todos.get(conn, card["id"]).state is \
        human_todos.HumanTodoState.RESOLVED


def test_pending_retry_blocked_by_task_circuit_waits_with_explicit_reason(env, monkeypatch):
    conn, _ = env
    _task(conn)
    wf = _wf(conn)
    _seed_task_circuit(conn)
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    conn.execute(
        "UPDATE workflow_steps SET status='pending', failure_reason='agent_exit_1', "
        "recovery_count=1, next_retry_at=? WHERE workflow_id=? AND step_id='S1'",
        (past, wf["id"]))
    conn.commit()

    started = []
    result = wf_service.advance(
        conn, wf["id"],
        starter=lambda r, tid, p, s: started.append(s) or {"id": "R-NEW"})
    assert result["started"] == []
    assert started == []
    step = _step(conn, wf["id"])
    assert step["status"] == "pending"
    assert step["next_retry_at"] == past
    row = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='dispatch.deferred' "
        "AND task_id='T1' AND step_id='S1' ORDER BY id DESC LIMIT 1").fetchone()
    payload = jloads(row["payload_json"], {})
    assert payload["reason"] == "task_circuit_open"
    assert payload["scope"] == policy.SCOPE_TASK_ROLE

    # Clearing the circuit lets the next advance dispatch the pending step.
    policy.clear(conn, "T1", "dev", scope=policy.SCOPE_TASK_ROLE,
                 actor="human", reason="test")
    conn.commit()
    result = wf_service.advance(
        conn, wf["id"],
        starter=lambda r, tid, p, s: {"id": "R-NEW2"})
    assert result["started"] == ["S1"]


# ---------------------------------------------------------------------------
# A3: stale provider escalation cards + autoheal pass
# ---------------------------------------------------------------------------

def test_runtime_resume_clears_provider_step_backoff_and_task_circuit(env):
    conn, _ = env
    _task(conn)
    wf = _wf(conn)
    _seed_task_circuit(conn)
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    conn.execute(
        "UPDATE workflow_steps SET status='pending', failure_reason='quota_exhausted', "
        "next_retry_at=? WHERE workflow_id=? AND step_id='S1'",
        (future, wf["id"]))
    conn.commit()

    runtime_quota.resume_runtime(conn, RT, actor="human", reason="provider up")
    conn.commit()

    step = _step(conn, wf["id"])
    assert step["next_retry_at"] is None
    task = tasks_service.get(conn, "T1")
    assert policy.evaluate(conn, task, "dev", audit=False).outcome == (
        policy.OUTCOME_ALLOW)


def test_autoheal_resolves_stale_provider_cards_dry_run_and_cap(env, monkeypatch):
    conn, _ = env
    _task(conn)
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    runtime_quota.observe_provider_failure(
        conn, task_id="T1", role="dev", run_id="R-OLD",
        failure_class="quota_exhausted",
        failure_log_tail_ref={"kind": "run_log", "run_id": "R-OLD"},
        now=old)
    conn.commit()
    card = conn.execute(
        "SELECT * FROM human_todos WHERE source='blocker_escalation'").fetchone()
    assert card is not None

    preview = autoheal.run(conn, dry_run=True)
    assert [c["todo_id"] for c in preview["stale_cards"]["candidates"]] == [
        card["id"]]
    assert human_todos.get(conn, card["id"]).state is \
        human_todos.HumanTodoState.OPEN
    assert preview["stale_cards"]["candidates"][0]["reason"] == "incident_expired"

    # A second stale card (pre-fix leftover) hits the per-run cap of 1.
    blocker_escalation.escalate(
        conn, "T1", sender="system",
        reason=f"runtime {RT} paused: provider rate_limited",
        level="l2", failure_class="rate_limited", run_id="R-OLD2",
        require_evidence=False,
        fingerprint=f"provider_limit:{RT}:old-2",
        extra_context={"runtime_quota_incident": {
            "runtime_id": RT, "failure_class": "rate_limited",
            "run_id": "R-OLD2", "opened_at": old.isoformat(),
            "task_id": "T1"}})
    conn.commit()
    monkeypatch.setattr(config, "AUTO_HEAL_DAILY_LIMIT", 10)
    capped = autoheal.run(conn, limit=1)
    assert len(capped["stale_cards"]["resolved"]) == 1
    assert capped["dry_run"] is False
    open_cards = [t for t in human_todos.list_open(conn)
                  if t.source == "blocker_escalation"]
    assert len(open_cards) == 1
    resolved = next(t for t in human_todos.list_todos(
        conn, states=["resolved"]) if t.source == "blocker_escalation")
    assert resolved.resolved_by == "system"
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE action='human_todo.resolved' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert "stale_provider_incident" in audit["payload_json"]


def test_provider_step_recovery_is_owned_by_unified_queue_not_autoheal(env):
    from anvil.services import durable_recovery

    conn, _ = env
    _task(conn)
    wf = _wf(conn)
    stamp = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='failed', failure_reason='quota_exhausted', "
        "ended_at=? WHERE workflow_id=? AND step_id='S1'",
        (stamp, wf["id"]))
    conn.commit()
    step_failure = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert step_failure["status"] == "failed"

    # The provider-only autoheal requeue pass is gone; it no longer mutates
    # failed provider Slices (stale-card cleanup remains).
    preview = autoheal.run(conn, dry_run=True)
    assert preview["provider_steps"]["requeued"] == []
    applied = autoheal.run(conn)
    assert applied["provider_steps"]["requeued"] == []
    assert _step(conn, wf["id"])["status"] == "failed"

    # The unified durable recovery policy/queue schedules the retry instead.
    recovered = durable_recovery.scan_failed_slices(conn, now=stamp)
    conn.commit()
    assert recovered["retried"] == [f"{wf['id']}:S1"]
    step = _step(conn, wf["id"])
    assert step["status"] == "pending"
    assert step["next_retry_at"]
    assert step["recovery_count"] == 1
    card = conn.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchone()
    assert card is not None
    assert card["state"] == "open"


def test_legacy_provider_class_required_for_unified_recovery(env):
    from anvil.services import durable_recovery

    conn, _ = env
    _task(conn)
    wf = _wf(conn)
    stamp = now_iso()
    log_dir = config.AGENTS_DIR / "dev" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    quota_log = log_dir / "run-legacy-quota.log"
    quota_log.write_text(
        "Agent turn output...\nAPI Error: 429 quota exhausted (TPD)\n",
        encoding="utf-8")
    plain_log = log_dir / "run-legacy-plain.log"
    plain_log.write_text("API error 429 quota exhausted (TPD)\n", encoding="utf-8")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "failure_class, log_path, started_at, ended_at) "
        "VALUES ('R-LEG-Q','dev','T1','failed',?, 'S1','quota_exhausted',?,?,?)",
        (wf["id"], str(quota_log), stamp, stamp))
    conn.execute(
        "UPDATE workflow_steps SET status='failed', failure_reason='agent_error', "
        "summary='agent_error rc=11', recovery_count=0, ended_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (stamp, wf["id"]))
    conn.commit()

    applied = durable_recovery.scan_failed_slices(conn, now=stamp)
    conn.commit()
    assert applied["retried"] == [f"{wf['id']}:S1"]
    step = _step(conn, wf["id"])
    assert step["status"] == "pending"
    assert step["failure_reason"] == "quota_exhausted"
    assert step["recovery_count"] == 1
    card = conn.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchone()
    assert card is not None
    assert json.loads(card["context"])["failure_class"] == "quota_exhausted"

    # A legacy agent_error with only transcript text is not reclassified as a
    # provider limit; it still flows through the generic technical policy.
    _task(conn, "T2")
    wf2 = wf_service.create_workflow(
        conn, "T2", {"steps": [{"id": "S1", "title": "slice", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "failure_class, log_path, started_at, ended_at) "
        "VALUES ('R-LEG-P','dev','T2','failed',?, 'S1','agent_error',?,?,?)",
        (wf2["id"], str(plain_log), stamp, stamp))
    conn.execute(
        "UPDATE workflow_steps SET status='failed', failure_reason='agent_error', "
        "summary='agent_error rc=11', recovery_count=0, ended_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (stamp, wf2["id"]))
    conn.commit()
    again = durable_recovery.scan_failed_slices(conn, now=stamp)
    conn.commit()
    assert again["retried"] == [f"{wf2['id']}:S1"]
    plain_step = _step(conn, wf2["id"])
    assert plain_step["failure_reason"] == "agent_error"
    plain_card = conn.execute(
        "SELECT 1 FROM human_todos WHERE source='step_failure' AND object_id=?",
        (f"{wf2['id']}:S1",)).fetchone()
    assert plain_card is None


# ---------------------------------------------------------------------------
# A5/P6: idle step-less run consecutive suspension cap
# ---------------------------------------------------------------------------

def test_idle_step_less_run_abandoned_after_suspend_cap_and_new_message_resets(env):
    conn, _ = env
    _task(conn)
    stamp = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, origin, "
        "started_at, idle_suspend_count) "
        "VALUES ('R-IDLE','dev','T1','suspended','idle','mention',?,3)",
        (stamp,))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, origin, "
        "started_at, idle_suspend_count) "
        "VALUES ('R-IDLE2','dev','T1','suspended','idle','mention',?,2)",
        (stamp,))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, origin, "
        "started_at, idle_suspend_count, wake_note) "
        "VALUES ('R-IDLE3','dev','T1','suspended','idle','mention',?,3,'new')",
        (stamp,))
    conn.commit()

    candidates = runs_service.idle_suspended_run_candidates(
        conn, now=now_iso(), ttl_seconds=999999)
    assert {c["run_id"] for c in candidates} == {"R-IDLE"}
    assert candidates[0]["reason"] == "idle_suspend_cap"
    reaped = runs_service.reap_idle_suspended_runs(
        conn, now=now_iso(), ttl_seconds=999999)
    assert reaped == 1
    statuses = {r["id"]: (r["status"], r["failure_class"])
                for r in conn.execute("SELECT id, status, failure_class FROM runs")}
    assert statuses["R-IDLE"] == ("abandoned", "idle_suspended_ttl")
    assert statuses["R-IDLE2"][0] == "suspended"
    assert statuses["R-IDLE3"][0] == "suspended"

    # A new message resets the consecutive-suspension window.
    runs_service.append_wake_note(conn, "R-IDLE3", "new message")
    conn.commit()
    count = conn.execute(
        "SELECT idle_suspend_count FROM runs WHERE id='R-IDLE3'").fetchone()[0]
    assert count == 0


def test_set_status_increments_idle_suspend_count(env):
    conn, _ = env
    _task(conn)
    run = runs_service.create_run(conn, "dev", "T1", origin="mention")
    runs_service.set_status(conn, run["id"], "running",
                            from_statuses=("created",))
    runs_service.set_status(
        conn, run["id"], "suspended", suspend_kind=runs_service.SUSPEND_IDLE,
        from_statuses=("running",))
    count = conn.execute(
        "SELECT idle_suspend_count FROM runs WHERE id=?", (run["id"],)).fetchone()[0]
    assert count == 1
    # Re-entering suspended without an intervening run does not double count.
    runs_service.set_status(
        conn, run["id"], "suspended", suspend_kind=runs_service.SUSPEND_IDLE)
    count = conn.execute(
        "SELECT idle_suspend_count FROM runs WHERE id=?", (run["id"],)).fetchone()[0]
    assert count == 1


# ---------------------------------------------------------------------------
# P8: failed-run recovery covers abandoned (empty) runs, skips intentional
# ---------------------------------------------------------------------------

def test_recover_failed_runs_includes_abandoned_and_skips_tagged(env):
    conn, db_path = env
    _task(conn, "T-R")
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, ended_at) "
        "VALUES ('R-AB','dev','T-R','abandoned',?,?)", (old, old))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, ended_at, "
        "failure_class) VALUES ('R-REAPED','dev','T-R','abandoned',?,?,"
        "'idle_suspended_ttl')", (old, old))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, ended_at, "
        "failure_class) VALUES ('R-USER','dev','T-R','abandoned',?,?,"
        "'abandoned_by_user')", (old, old))
    conn.commit()

    Scheduler(db_path, _Orch())._recover_failed_runs(conn)

    rows = conn.execute(
        "SELECT id, recovery_of_run_id, status FROM runs WHERE task_id='T-R' "
        "AND id NOT IN ('R-AB','R-REAPED','R-USER')").fetchall()
    assert len(rows) == 1
    assert rows[0]["recovery_of_run_id"] == "R-AB"
    assert rows[0]["status"] == "created"


# ---------------------------------------------------------------------------
# P7: recovery_reason audit marker
# ---------------------------------------------------------------------------

def test_set_status_records_recovery_reason(env):
    conn, _ = env
    _task(conn)
    run = runs_service.create_run(conn, "dev", "T1", origin="mention")
    runs_service.set_status(conn, run["id"], "running",
                            from_statuses=("created",))
    runs_service.set_status(
        conn, run["id"], "suspended", suspend_kind=runs_service.SUSPEND_SYSTEM_RESTART,
        from_statuses=("running",))
    conn.commit()
    runs_service.set_status(
        conn, run["id"], "projecting",
        from_statuses=("suspended",), recovery_reason="restart_recovery")
    conn.commit()
    row = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='run.status_changed' "
        "AND run_id=? ORDER BY id DESC LIMIT 1", (run["id"],)).fetchone()
    payload = jloads(row["payload_json"], {})
    assert payload["status"] == "projecting"
    assert payload["recovery_reason"] == "restart_recovery"


def test_restart_recovery_passes_recovery_reason_to_pump(env):
    conn, db_path = env
    _task(conn)
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, origin, "
        "started_at) VALUES ('R-SR','dev','T1','suspended','system_restart',"
        "'step',?)", (old,))
    conn.commit()
    orch = _Orch()
    Scheduler(db_path, orch)._resume_restarted_runs(conn)
    assert any(run == "R-SR" and event == "resume"
               and payload.get("recovery_reason") == "restart_recovery"
               for run, event, payload in orch.calls)


def test_restart_recovery_skips_step_less_mention_without_message(env):
    conn, db_path = env
    _task(conn)
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, origin, "
        "started_at, idle_suspend_count) VALUES "
        "('R-MENT','dev','T1','suspended','system_restart','mention',?,3)",
        (old,))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, origin, "
        "started_at, idle_suspend_count) VALUES "
        "('R-REC','dev','T1','suspended','system_restart','recovery',?,3)",
        (old,))
    conn.commit()
    orch = _Orch()
    Scheduler(db_path, orch)._resume_restarted_runs(conn)
    assert orch.calls == []
    for rid in ("R-MENT", "R-REC"):
        row = conn.execute(
            "SELECT status, suspend_kind FROM runs WHERE id=?", (rid,)).fetchone()
        assert row["status"] == "suspended"
        assert row["suspend_kind"] == "idle"


# ---------------------------------------------------------------------------
# P9: lesson HITL card context must not churn quality.checked_at
# ---------------------------------------------------------------------------

def test_lesson_sync_is_stable_across_ticks(env):
    conn, _ = env
    tests_dir = Path(__file__).resolve().parent
    if str(tests_dir) not in sys.path:
        sys.path.insert(0, str(tests_dir))
    from lesson_fixtures import lesson_fields

    conn.execute(
        "INSERT INTO lessons (id, content, tags_json, status, created_at, repo, "
        "title, tldr, fields_json, lifecycle, hit_count, recall_count) "
        "VALUES ('L-STABLE','测试内容','[]','pending',"
        "'2026-12-14T01:00:00+00:00','shared','标题','摘要',?,'active',0,0)",
        (json.dumps(lesson_fields(), ensure_ascii=False),))
    conn.commit()

    first = human_todos.sync(conn, now="2026-12-14T01:00:01+00:00")
    assert first["created"] == 1
    second = human_todos.sync(conn, now="2026-12-14T01:00:06+00:00")
    assert second["updated"] == 0
    assert second["unchanged"] == 1
    audits = conn.execute(
        "SELECT COUNT(*) FROM audit WHERE action='human_todo.updated'"
    ).fetchone()[0]
    assert audits == 0
