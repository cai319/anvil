"""#470: unified recovery policy/queue across every failure class.

Provider, context-fit, restart, technical, semantic and budget failures all
flow through one recovery policy and one failed-Slice queue. Provider runtime
cards/circuits stay intact; the old provider-only autoheal requeue path is gone.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import autoheal
from anvil.services import durable_recovery
from anvil.services import human_todos
from anvil.services import leases
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.util import ConflictError, now_iso

WID = "W1"
STEP = "S1"


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "AUTO_RECOVER_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "AUTO_RECOVER_BACKOFF_SECONDS", 10.0)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_BACKOFF_SECONDS", 3600.0)
    monkeypatch.setattr(config, "DISPATCH_QUOTA_COOLDOWN_SECONDS", 0.0)
    monkeypatch.setattr(config, "PROVIDER_STEP_AUTO_RETRY_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_STEP_AUTO_RETRY_SECONDS", 0.0)
    monkeypatch.setattr(config, "AUTO_HEAL_ENABLED", True)
    monkeypatch.setattr(config, "AUTO_HEAL_DAILY_LIMIT", 200)
    # Isolate from the independent task-role transient backoff (#471).
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD", 100)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "unified.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','task','in_progress',?,?)", (now, now))
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


def _workflow(conn, *, status: str = "pending") -> dict:
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": STEP, "title": "slice", "role": "dev"}]})
    conn.execute(
        "UPDATE workflow_steps SET status=? WHERE workflow_id=? AND step_id=?",
        (status, wf["id"], STEP))
    conn.commit()
    return wf


def _failed_step(conn, *, reason: str, recovery_count: int = 0,
                 now: str | None = None) -> tuple[dict, str]:
    wf = _workflow(conn)
    stamp = now or now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='failed', failure_reason=?, "
        "recovery_count=?, ended_at=? WHERE workflow_id=? AND step_id=?",
        (reason, recovery_count, stamp, wf["id"], STEP))
    conn.commit()
    return wf, wf["id"]


def _row(conn, wid: str) -> dict:
    return dict(conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (wid, STEP)).fetchone())


def _todos(conn, source: str = "step_failure") -> list:
    return [t for t in human_todos.list_todos(conn) if t.source == source]


def _running_step(conn, *, run_id: str = "R1") -> tuple[dict, str]:
    wf = _workflow(conn, status="running")
    stamp = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "started_at) VALUES (?, 'dev', 'T1', 'running', ?, ?, ?)",
        (run_id, wf["id"], STEP, stamp))
    conn.execute(
        "UPDATE workflow_steps SET run_id=?, started_at=? "
        "WHERE workflow_id=? AND step_id=?", (run_id, stamp, wf["id"], STEP))
    conn.commit()
    return wf, wf["id"]


# ---------------------------------------------------------------------------
# Unified policy: every failure class is classified and queued
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("failure_class,budget_used", [
    ("quota_exhausted", 1),
    ("rate_limited", 1),
    ("context_overflow", 1),
    ("context_rotation_loop", 1),
    ("agent_exit_1", 1),
    ("platform_timeout", 1),
    # ADR-0007: backend restart is not an agent failure; no budget consumed.
    ("system_restart", 0),
])
def test_retryable_failure_classes_use_unified_recovery_queue(
        env, failure_class, budget_used):
    conn = env
    now = now_iso()
    wf, wid = _failed_step(conn, reason=failure_class, now=now)

    report = durable_recovery.scan_failed_slices(conn, now=now)
    conn.commit()

    assert report["retried"] == [f"{wid}:{STEP}"]
    step = _row(conn, wid)
    assert step["status"] == "pending"
    assert step["failure_reason"] == failure_class
    assert step["recovery_count"] == budget_used
    assert step["next_retry_at"]
    # Cold retry carries a bounded failure note; restart preserves the session.
    if failure_class == "system_restart":
        assert step["failure_note"] is None
    else:
        assert step["failure_note"] and failure_class in step["failure_note"]


@pytest.mark.parametrize("failure_class", [
    "human_rejected",
    "spec_error",
    "contract_violation",
    "permission_denied",
    "semantic_conflict",
    "token_budget_exceeded",
    "slice_token_budget_exceeded",
    "logical_step_token_budget_exceeded",
    "step_wake_budget_exhausted",
])
def test_terminal_failure_classes_use_unified_escalation(env, failure_class):
    conn = env
    now = now_iso()
    _, wid = _failed_step(conn, reason=failure_class, now=now)

    first = durable_recovery.scan_failed_slices(conn, now=now)
    second = durable_recovery.scan_failed_slices(conn, now=now)
    conn.commit()

    assert first["escalated"] == [f"{wid}:{STEP}"]
    assert second["escalated"] == []
    assert second["deduped"] == [f"{wid}:{STEP}"]
    step = _row(conn, wid)
    assert step["status"] == "failed"
    assert step["recovery_count"] == 0
    todos = _todos(conn)
    assert len(todos) == 1
    assert todos[0].context["failure_class"] == failure_class


def test_exhausted_budget_escalates_instead_of_retrying(env):
    conn = env
    now = now_iso()
    _, wid = _failed_step(
        conn, reason="quota_exhausted", recovery_count=3, now=now)

    report = durable_recovery.scan_failed_slices(conn, now=now)
    conn.commit()

    assert report["retried"] == []
    assert report["escalated"] == [f"{wid}:{STEP}"]
    assert _row(conn, wid)["status"] == "failed"
    assert len(_todos(conn)) == 1


def test_restart_failure_preserves_consumed_budget(env):
    conn = env
    now = now_iso()
    _, wid = _failed_step(
        conn, reason="system_restart", recovery_count=2, now=now)

    report = durable_recovery.scan_failed_slices(conn, now=now)
    conn.commit()

    assert report["retried"] == [f"{wid}:{STEP}"]
    assert _row(conn, wid)["recovery_count"] == 2


# ---------------------------------------------------------------------------
# Provider policy/cards stay intact without the autoheal-only requeue path
# ---------------------------------------------------------------------------

def test_provider_failure_uses_unified_retry_and_preserves_provider_card(env):
    conn = env
    _, wid = _running_step(conn)

    workflow_execution.fail_step(
        conn, wid, STEP, "quota exhausted", "quota_exhausted",
        failure_class="quota_exhausted")

    step = _row(conn, wid)
    assert step["status"] == "pending"
    assert step["failure_reason"] == "quota_exhausted"
    assert step["next_retry_at"]
    assert step["recovery_count"] == 1
    todos = _todos(conn)
    assert len(todos) == 1
    assert todos[0].context["workflow_id"] == wid
    assert todos[0].context["step_id"] == STEP
    assert todos[0].context["failure_class"] == "quota_exhausted"
    comment = conn.execute(
        "SELECT payload_json FROM activities WHERE task_id='T1' "
        "AND kind='comment' ORDER BY id DESC LIMIT 1").fetchone()
    assert comment is not None
    assert json.loads(comment["payload_json"])["failure_class"] == "quota_exhausted"


def test_autoheal_no_longer_requeues_provider_steps(env):
    conn = env
    now = now_iso()
    _, wid = _failed_step(conn, reason="quota_exhausted", now=now)

    report = autoheal.run(conn, now=now)
    conn.commit()

    assert report["provider_steps"]["requeued"] == []
    assert _row(conn, wid)["status"] == "failed"
    # The unified durable-recovery queue owns the retry instead.
    recovered = durable_recovery.scan_failed_slices(conn, now=now)
    conn.commit()
    assert recovered["retried"] == [f"{wid}:{STEP}"]
    assert _row(conn, wid)["status"] == "pending"


def test_unified_recovery_ignores_legacy_provider_text(
        env, tmp_path):
    conn = env
    now = now_iso()
    wf, wid = _failed_step(conn, reason="agent_error", now=now)
    log = tmp_path / "legacy-quota.log"
    log.write_text(
        "Agent turn output...\nAPI Error: 429 quota exhausted (TPD)\n",
        encoding="utf-8")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
        "step_id, failure_class, log_path, started_at, ended_at) "
        "VALUES ('R-LEG','dev','T1','failed',?, ?, 'agent_error', ?, ?, ?)",
        (wid, STEP, str(log), now, now))
    conn.commit()

    report = durable_recovery.scan_failed_slices(conn, now=now)
    conn.commit()

    assert report["retried"] == [f"{wid}:{STEP}"]
    step = _row(conn, wid)
    assert step["status"] == "pending"
    assert step["failure_reason"] == "agent_error"
    assert step["recovery_count"] == 1


# ---------------------------------------------------------------------------
# Lease owner/fence validation & idempotent retries
# ---------------------------------------------------------------------------

def _lease_conn(tmp_path):
    conn = connect(str(tmp_path / "lease470.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','todo',?,?)", (now, now))
    conn.commit()
    return conn


def test_wrong_owner_or_fence_cannot_renew_release_or_complete_lease(tmp_path):
    conn = _lease_conn(tmp_path)
    lease = leases.acquire(
        conn, "step", "W1:S1", holder="dev", run_id="R1", ttl_seconds=60)
    fence = int(lease["fence"])

    for kwargs in (
        {"owner": "qa", "fence": fence},
        {"holder": "qa", "fence_token": fence},
        {"owner": lease["holder_type"], "fence": fence},
        {"owner": "dev", "fence": fence + 1},
        {"run_id": "R2", "fence": fence},
    ):
        with pytest.raises(ConflictError):
            leases.renew(conn, lease["id"], ttl_seconds=60, commit=False, **kwargs)
    row = conn.execute(
        "SELECT status, holder, fence, renewed_at FROM leases WHERE id=?",
        (lease["id"],)).fetchone()
    assert row["status"] == "active"
    assert row["holder"] == "dev"
    assert row["fence"] == fence

    for kwargs in (
        {"owner": "qa", "fence": fence},
        {"owner": lease["holder_type"], "fence": fence},
        {"owner": "dev", "fence": fence + 1},
    ):
        with pytest.raises(ConflictError):
            leases.release(conn, lease["id"], commit=False, **kwargs)
        with pytest.raises(ConflictError):
            leases.complete(conn, lease["id"], commit=False, **kwargs)
    assert conn.execute(
        "SELECT status FROM leases WHERE id=?", (lease["id"],)
    ).fetchone()["status"] == "active"

    completed = leases.complete(
        conn, lease["id"], owner="dev", run_id="R1", fence=fence)
    assert completed["status"] == "completed"
    # Repeated completion/release is a validated no-op, never resurrects it.
    with pytest.raises(ConflictError):
        leases.complete(conn, lease["id"], owner="dev", fence=fence)
    conn.close()


def test_expired_lease_cannot_renew_complete_or_release_with_credentials(tmp_path):
    conn = _lease_conn(tmp_path)
    lease = leases.acquire(
        conn, "step", "W1:S1", holder="dev", run_id="R1", ttl_seconds=60)
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    conn.execute(
        "UPDATE leases SET expires_at=? WHERE id=?", (past, lease["id"]))
    conn.commit()

    with pytest.raises(ConflictError, match="lease_expired"):
        leases.renew(conn, lease["id"], owner="dev", fence=lease["fence"])
    assert conn.execute(
        "SELECT status FROM leases WHERE id=?", (lease["id"],)
    ).fetchone()["status"] == "expired"

    # Re-acquire a fresh lease, force it expired, and verify release/complete.
    fresh = leases.acquire(
        conn, "step", "W1:S2", holder="dev", run_id="R2", ttl_seconds=60)
    conn.execute(
        "UPDATE leases SET expires_at=? WHERE id=?", (past, fresh["id"]))
    conn.commit()
    for call in (leases.release, leases.complete):
        with pytest.raises(ConflictError, match="lease_expired"):
            call(conn, fresh["id"], owner="dev", fence=fresh["fence"])
    assert conn.execute(
        "SELECT status FROM leases WHERE id=?", (fresh["id"],)
    ).fetchone()["status"] in ("active", "expired")
    conn.close()


def test_duplicate_human_retry_is_idempotent(env):
    conn = env
    now = now_iso()
    _, wid = _failed_step(conn, reason="agent_exit_1", now=now)

    first = workflow_execution.retry_step(conn, wid, STEP)
    assert first["steps"][0]["status"] == "pending"
    events_after_first = conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='step.retried'"
    ).fetchone()[0]
    # Duplicate click/concurrent retry after the step is already pending and
    # clean must not error, double-count, or duplicate lease/event side effects.
    second = workflow_execution.retry_step(conn, wid, STEP)
    assert second["steps"][0]["status"] == "pending"
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE event_type='step.retried'"
    ).fetchone()[0] == events_after_first
    assert leases.active(conn, "step", f"{wid}:{STEP}") is None


def test_pending_human_decisions_do_not_starve_later_failures(env):
    wf = wf_service.create_workflow(env, "T1", {"steps": [
        {"id": step, "title": step, "role": "dev"} for step in ("A", "B", "C")]})
    wid = wf["id"]
    env.execute(
        "UPDATE workflow_steps SET status='failed', failure_reason='agent_exit_1', "
        "recovery_count=11, ended_at=? WHERE workflow_id=?", (now_iso(), wid))
    env.commit()

    first = durable_recovery.scan_failed_slices(env, limit=2)
    assert first["escalated"] == [f"{wid}:A", f"{wid}:B"]
    last = durable_recovery.scan_failed_slices(
        env, limit=2, after=first["next_cursor"])
    assert last["escalated"] == [f"{wid}:C"]
    assert last["next_cursor"] is None
    again = durable_recovery.scan_failed_slices(env, limit=2, after=last["next_cursor"])
    assert again["deduped"] == first["escalated"]
    assert len(_todos(env)) == 3


def test_missing_context_scan_emits_only_one_escalation(env):
    conn = env
    _failed_step(conn, reason="context_input_missing")
    for _ in range(3):
        assert durable_recovery.scan_failed_slices(conn)["retried"] == []
        conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM audit WHERE action='step.recovery_escalated'").fetchone()[0] == 1
    assert not _todos(conn)


def test_expired_budget_card_does_not_repeat_audit_on_every_scan(env):
    conn = env
    _, wid = _failed_step(conn, reason="step_wake_budget_exhausted")
    durable_recovery.scan_failed_slices(conn)
    human_todos.expire(conn, _todos(conn)[0].id, by="system")
    conn.commit()
    for _ in range(3):
        durable_recovery.scan_failed_slices(conn)
        conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM audit WHERE action='step.recovery_escalated'").fetchone()[0] == 1
    # A new attempt is independently reportable, even with the same reason.
    conn.execute("UPDATE workflow_steps SET recovery_count=recovery_count+1 WHERE workflow_id=?", (wid,))
    assert durable_recovery.scan_failed_slices(conn)["escalated"] == [f"{wid}:{STEP}"]


def test_failed_slice_is_not_hidden_by_stale_projection(env):
    conn = env
    _, wid = _failed_step(conn, reason="spec_error")
    conn.execute("DROP TRIGGER IF EXISTS trg_workflow_steps_sync_slice_v1")
    conn.execute("UPDATE workflow_steps SET status='pending' WHERE workflow_id=?", (wid,))
    conn.commit()
    assert durable_recovery.scan_failed_slices(conn)["escalated"] == [f"{wid}:{STEP}"]
    assert durable_recovery.scan_failed_slices(conn)["deduped"] == [f"{wid}:{STEP}"]
