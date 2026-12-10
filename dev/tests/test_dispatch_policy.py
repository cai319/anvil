"""#303 dispatch decision seam.

Tests exercise the module interface (``dispatch_policy.evaluate``) with
injected time and seeded run histories. The shadow guarantee is checked at the
scheduler/claim seams: the decision is audited but never changes behavior while
``DISPATCH_CIRCUIT_BREAKER`` is off.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import dispatch_policy as policy
from anvil.services import governance
from anvil.services import tasks as tasks_service
from anvil.util import ConflictError, now_iso

NOW = datetime(2026, 1, 1, 0, 10, tzinfo=timezone.utc)


def _ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat()


def _run(run_id: str, *, status: str = "failed", failure_class: str = "agent_exit_1",
         minutes_ago: float = 1.0, recovery_exhausted: int = 0,
         log_tail_ref: dict | None = None) -> dict:
    return {
        "id": run_id,
        "status": status,
        "failure_class": failure_class,
        "recovery_exhausted": recovery_exhausted,
        "ended_at": _ago(minutes_ago),
        "failure_log_tail_ref": log_tail_ref,
    }


def _decide(history, *, runtime_history=(), override=None, now=NOW):
    return policy.evaluate(
        None, {"id": "T1"}, "dev", now=now,
        run_history=history, runtime_history=runtime_history,
        override=override)


# ---------------------------------------------------------------------------
# Decision matrix
# ---------------------------------------------------------------------------

def test_empty_history_allows_dispatch():
    decision = _decide([])
    assert decision.outcome == policy.OUTCOME_ALLOW
    assert decision.allows_dispatch()
    assert decision.scope is None
    assert decision.backoff_until is None


def test_quota_failure_pauses_runtime():
    ref = {"kind": "run_log", "run_id": "R1", "url": "/runs/R1/log"}
    decision = _decide(
        [], runtime_history=[_run("R1", failure_class="quota_exhausted",
                                  log_tail_ref=ref)])
    assert decision.outcome == policy.OUTCOME_PAUSED_BY_QUOTA
    assert decision.scope == policy.SCOPE_RUNTIME
    assert decision.backoff_until is not None
    assert decision.evidence["provider_failure"]["run_id"] == "R1"
    assert decision.evidence["provider_failure"]["log_tail_ref"] == ref
    assert decision.circuit[policy.SCOPE_RUNTIME]["state"] == "open"


def test_rate_limit_opens_runtime_circuit():
    decision = _decide(
        [], runtime_history=[_run("R1", failure_class="rate_limited")])
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert decision.scope == policy.SCOPE_RUNTIME


def test_quota_cool_down_expires_and_allows():
    decision = _decide(
        [], runtime_history=[
            _run("R1", failure_class="quota_exhausted", minutes_ago=120)])
    assert decision.outcome == policy.OUTCOME_ALLOW


def test_transient_failures_back_off_with_2m_then_5m():
    first = _decide([_run("R1", minutes_ago=0.5)])
    assert first.outcome == policy.OUTCOME_BACKOFF
    assert first.scope == policy.SCOPE_TASK_ROLE
    assert first.backoff_until == (
        NOW.replace(microsecond=0) - timedelta(seconds=30)
        + timedelta(seconds=120)).isoformat()

    second = _decide([
        _run("R2", minutes_ago=0.5),
        _run("R1", minutes_ago=1.5),
    ])
    assert second.outcome == policy.OUTCOME_BACKOFF
    assert second.evidence["consecutive_transient_failures"] == 2


def test_three_consecutive_failures_open_task_role_circuit():
    decision = _decide([
        _run("R3", minutes_ago=1),
        _run("R2", minutes_ago=2),
        _run("R1", minutes_ago=3),
    ])
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert decision.scope == policy.SCOPE_TASK_ROLE
    assert decision.circuit[policy.SCOPE_TASK_ROLE]["consecutive_failures"] == 3
    assert set(decision.evidence["run_ids"]) == {"R1", "R2", "R3"}


def test_open_circuit_allows_after_backoff_window():
    decision = _decide(
        [
            _run("R3", minutes_ago=60),
            _run("R2", minutes_ago=61),
            _run("R1", minutes_ago=62),
        ])
    assert decision.outcome == policy.OUTCOME_ALLOW


def test_successful_run_resets_the_streak():
    decision = _decide([
        _run("R4", status="completed", failure_class="", minutes_ago=0.5),
        _run("R3", minutes_ago=1),
        _run("R2", minutes_ago=2),
        _run("R1", minutes_ago=3),
    ])
    assert decision.outcome == policy.OUTCOME_ALLOW


def test_unknown_failure_keeps_agent_exit_class_and_counts():
    decision = _decide([_run("R1", failure_class="agent_exit_7")])
    assert decision.outcome == policy.OUTCOME_BACKOFF
    assert decision.evidence["failure_classes"] == ["agent_exit_7"]
    assert decision.evidence["latest_failure_class"] == "agent_exit_7"


def test_recovery_exhausted_counts_as_failure():
    decision = _decide([
        _run("R3", failure_class="transient_exit", recovery_exhausted=1),
        _run("R2", failure_class="transient_exit", recovery_exhausted=1),
        _run("R1", failure_class="transient_exit", recovery_exhausted=1),
    ])
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert decision.evidence["consecutive_transient_failures"] == 3


def test_human_rejection_does_not_open_a_circuit():
    decision = _decide([_run("R1", failure_class="human_rejected")])
    assert decision.outcome == policy.OUTCOME_ALLOW


def test_manual_override_resumes_a_circuit():
    history = [
        _run("R3", minutes_ago=1),
        _run("R2", minutes_ago=2),
        _run("R1", minutes_ago=3),
    ]
    decision = _decide(
        history, override={"action": "resume", "scope": "task_role"})
    assert decision.outcome == policy.OUTCOME_ALLOW
    assert decision.override_applied is True
    # The circuit is still reported as open for observability.
    assert decision.circuit[policy.SCOPE_TASK_ROLE]["state"] == "open"


def test_override_scope_does_not_clear_other_scope():
    decision = _decide(
        [ _run("R1", minutes_ago=1) ],
        override={"action": "resume", "scope": "runtime"})
    assert decision.outcome == policy.OUTCOME_BACKOFF
    assert decision.override_applied is False


def test_unexpired_external_circuit_is_honoured():
    decision = policy.evaluate(
        None, {"id": "T1"}, "dev", now=NOW, run_history=[],
        runtime_history=[],
        circuit_state={policy.SCOPE_RUNTIME: {
            "state": "open",
            "failure_class": "rate_limited",
            "open_until": (NOW + timedelta(minutes=5)).isoformat(),
        }})
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert decision.scope == policy.SCOPE_RUNTIME


def test_shadow_and_enforced_flags_reflect_config(monkeypatch):
    assert _decide([]).shadow is True
    assert _decide([]).enforced is False
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", True)
    enforced = _decide([])
    assert enforced.shadow is False
    assert enforced.enforced is True


# ---------------------------------------------------------------------------
# DB-backed loading and seam integration
# ---------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for name in ("DATA_DIR", "AGENTS_DIR", "TASK_WORKSPACES_DIR", "SANDBOX_DIR"):
        if hasattr(config, name):
            monkeypatch.setattr(config, name, data / name.lower())
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", False)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "policy.db"))
    now = now_iso()
    for slug in ("qa", "dev"):
        conn.execute(
            "INSERT INTO roles (slug,display_name,home_path,definition_json,"
            "created_at,updated_at,enabled) VALUES (?,?,?,'{}',?,?,1)",
            (slug, slug.upper(), str(data / "agents" / slug), now, now))
    conn.commit()
    yield conn
    conn.close()


def _seed_failed_runs(conn, task_id: str, role: str, count: int = 3) -> list[str]:
    ids = []
    real_now = datetime.now(timezone.utc)
    for i in range(count):
        run_id = f"{task_id}-R{i}"
        stamp = (real_now - timedelta(minutes=i + 1)).isoformat()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "started_at, ended_at) VALUES (?,?,?,'failed','agent_exit_1',?,?)",
            (run_id, role, task_id, stamp, stamp))
        ids.append(run_id)
    conn.commit()
    return ids


def test_evaluate_loads_run_history_from_the_database(env):
    conn = env
    task = tasks_service.create(conn, title="t", assignee="qa")
    _seed_failed_runs(conn, task["id"], "qa", count=3)
    decision = policy.evaluate(conn, task, "qa", audit=False)
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert decision.evidence["consecutive_transient_failures"] == 3


def test_shadow_claim_is_unchanged_and_audited(env):
    conn = env
    task = tasks_service.create(conn, title="t", assignee="qa")
    _seed_failed_runs(conn, task["id"], "qa", count=3)
    assert config.DISPATCH_CIRCUIT_BREAKER is False  # shadow fixture

    result = tasks_service.claim(conn, task["id"], "qa")

    assert result["status"] == "in_progress"
    row = conn.execute(
        "SELECT action, payload_json FROM audit WHERE task_id=? "
        "AND action='dispatch.decision' ORDER BY id DESC LIMIT 1",
        (task["id"],)).fetchone()
    assert row is not None
    assert '"outcome": "circuit_open"' in row["payload_json"]


def test_enforced_claim_is_blocked_by_the_shared_decision(env, monkeypatch):
    conn = env
    task = tasks_service.create(conn, title="t", assignee="qa")
    _seed_failed_runs(conn, task["id"], "qa", count=3)
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", True)

    with pytest.raises(ConflictError) as exc:
        tasks_service.claim(conn, task["id"], "qa")
    assert "dispatch paused (circuit_open)" in str(exc.value)


def test_scheduler_and_claim_share_one_decision_surface(env, monkeypatch):
    conn = env
    calls: list[tuple[str, str]] = []
    original = policy.evaluate

    def recording(conn_, task, role, *args, **kwargs):
        calls.append((str((task or {}).get("id")), str(role)))
        return original(conn_, task, role, *args, **kwargs)

    monkeypatch.setattr(policy, "evaluate", recording)

    tick_task = tasks_service.create(conn, title="tick", assignee="qa")
    _seed_failed_runs(conn, tick_task["id"], "qa", count=3)
    governance.tick(conn, dispatch=True)

    claim_task = tasks_service.create(conn, title="claim", assignee="qa")
    tasks_service.claim(conn, claim_task["id"], "qa")

    assert (tick_task["id"], "qa") in calls
    assert (claim_task["id"], "qa") in calls


def test_shadow_tick_still_wakes_and_audits(env):
    conn = env
    task = tasks_service.create(conn, title="tick", assignee="qa")
    _seed_failed_runs(conn, task["id"], "qa", count=3)

    result = governance.tick(conn, dispatch=True)

    assert result["woken"] == 1
    run = conn.execute(
        "SELECT status FROM runs WHERE task_id=? AND role_slug='qa' "
        "AND status='created'", (task["id"],)).fetchone()
    assert run is not None
    row = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id=? "
        "AND action='dispatch.decision' ORDER BY id DESC LIMIT 1",
        (task["id"],)).fetchone()
    assert row is not None
    assert '"outcome": "circuit_open"' in row["payload_json"]
