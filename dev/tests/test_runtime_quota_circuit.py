"""#308 runtime quota circuit, incident escalation and manual resume.

The dispatch decision itself (#303) already derives a runtime-scoped provider
circuit from run history. These tests cover the #308 additions: enforcement
pauses every task on the runtime, one escalation per incident, manual resume,
automatic cool-down, unaffected runtimes and the intact transient per-pair
circuit.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import dispatch_policy as policy
from anvil.services import governance
from anvil.services import human_todos
from anvil.services import runs as runs_service
from anvil.services import runtime_quota
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

RT_A = "rt-alpha"
RT_B = "rt-beta"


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
    conn = connect(str(tmp_path / "quota.db"))
    stamp = now_iso()
    for slug, runtime in (("qa-alpha", RT_A), ("qa-beta", RT_B)):
        definition = json.dumps({
            "runtime": {"id": runtime},
            "concurrency": {"max_parallel": 2},
        })
        conn.execute(
            "INSERT INTO roles (slug,display_name,home_path,definition_json,"
            "created_at,updated_at,enabled) VALUES (?,?,?,?,?,?,1)",
            (slug, slug, str(data / "agents" / slug), definition, stamp, stamp))
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


def _log_ref(run_id: str) -> dict:
    return {"kind": "run_log", "run_id": run_id,
            "log_path": f"/tmp/{run_id}.log", "offset": 12, "bytes": 4,
            "url": f"/runs/{run_id}/log"}


def _fail_run(conn, *, role: str, task_id: str, failure_class: str,
              ref: dict | None = None) -> str:
    run = runs_service.create_run(conn, role, task_id)
    assert runs_service.set_status(
        conn, run["id"], "running", from_statuses=("created",))
    assert runs_service.set_status(
        conn, run["id"], "failed", ended_at=now_iso(),
        failure_class=failure_class,
        failure_log_tail_ref=ref or _log_ref(run["id"]),
        from_statuses=("running",))
    return run["id"]


def _seed_failed_runs(conn, task_id: str, role: str, count: int = 3, *,
                      failure_class: str = "agent_exit_1") -> None:
    stamp = datetime.now(timezone.utc)
    for i in range(count):
        at = (stamp - timedelta(minutes=i + 1)).isoformat()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "started_at, ended_at) VALUES (?,?,?,'failed',?,?,?)",
            (f"{task_id}-R{i}", role, task_id, failure_class, at, at))
    conn.commit()


def _open_blocker_todos(conn) -> list:
    return human_todos.list_open(conn, kinds=["l2_request"])


def _created_runs(conn, task_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id=? AND status='created'",
        (task_id,)).fetchone()["n"]


# ---------------------------------------------------------------------------
# Enforcement: runtime pause / unaffected runtimes / transient intact
# ---------------------------------------------------------------------------

def test_quota_failure_pauses_every_task_on_the_runtime(env, monkeypatch):
    conn = env
    task_a = tasks_service.create(conn, title="alpha work", assignee="qa-alpha")
    other_a = tasks_service.create(conn, title="more alpha", assignee="qa-alpha")
    task_b = tasks_service.create(conn, title="beta work", assignee="qa-beta")

    _fail_run(conn, role="qa-alpha", task_id=task_a["id"],
              failure_class="quota_exhausted")
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", True)

    # Both tasks on rt-alpha are paused; rt-beta keeps dispatching.
    assert policy.evaluate(conn, task_a, "qa-alpha", audit=False).outcome == (
        policy.OUTCOME_PAUSED_BY_QUOTA)
    assert policy.evaluate(conn, other_a, "qa-alpha", audit=False).outcome == (
        policy.OUTCOME_PAUSED_BY_QUOTA)
    assert policy.evaluate(conn, task_b, "qa-beta", audit=False).outcome == (
        policy.OUTCOME_ALLOW)

    result = governance.tick(conn, dispatch=True)
    assert result["woken"] == 1
    assert _created_runs(conn, task_a["id"]) == 0
    assert _created_runs(conn, other_a["id"]) == 0
    assert _created_runs(conn, task_b["id"]) == 1


def test_rate_limited_opens_the_runtime_circuit(env, monkeypatch):
    conn = env
    task = tasks_service.create(conn, title="alpha", assignee="qa-alpha")
    _fail_run(conn, role="qa-alpha", task_id=task["id"],
              failure_class="rate_limited")
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", True)
    decision = policy.evaluate(conn, task, "qa-alpha", audit=False)
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert decision.scope == policy.SCOPE_RUNTIME


def test_transient_per_task_role_circuit_is_unchanged(env, monkeypatch):
    conn = env
    task = tasks_service.create(conn, title="flaky", assignee="qa-beta")
    _seed_failed_runs(conn, task["id"], "qa-beta", count=3)
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", True)

    decision = policy.evaluate(conn, task, "qa-beta", audit=False)
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert decision.scope == policy.SCOPE_TASK_ROLE
    assert decision.evidence["consecutive_transient_failures"] == 3
    # A different runtime is not affected by another pair's transient circuit.
    assert policy.evaluate(conn, task, "qa-alpha", audit=False).outcome == (
        policy.OUTCOME_ALLOW)


def test_provider_failure_does_not_open_a_task_role_circuit(env):
    conn = env
    task = tasks_service.create(conn, title="alpha", assignee="qa-alpha")
    _seed_failed_runs(
        conn, task["id"], "qa-alpha", count=1,
        failure_class="quota_exhausted")
    decision = policy.evaluate(conn, task, "qa-alpha", audit=False)
    assert decision.outcome == policy.OUTCOME_PAUSED_BY_QUOTA
    assert decision.scope == policy.SCOPE_RUNTIME
    assert decision.evidence["consecutive_transient_failures"] == 0


# ---------------------------------------------------------------------------
# One escalation per incident
# ---------------------------------------------------------------------------

def test_one_escalation_per_quota_incident(env):
    conn = env
    task_a = tasks_service.create(conn, title="alpha one", assignee="qa-alpha")
    task_b = tasks_service.create(conn, title="alpha two", assignee="qa-alpha")

    run_a = _fail_run(conn, role="qa-alpha", task_id=task_a["id"],
                      failure_class="quota_exhausted")
    run_b = _fail_run(conn, role="qa-alpha", task_id=task_b["id"],
                      failure_class="rate_limited")

    todos = _open_blocker_todos(conn)
    assert len(todos) == 1
    todo = todos[0]
    assert todo.object_type == "blocker"
    assert todo.context["failure_class"] == "quota_exhausted"
    assert todo.context["runtime_quota_incident"]["runtime_id"] == RT_A
    # The card carries the first run's canonical class + log-tail evidence.
    ref = todo.evidence_refs[0]
    assert ref["failure_class"] == "quota_exhausted"
    assert ref["failure_log_tail_ref"]["run_id"] == run_a
    assert ref["failure_log_tail_ref"]["url"] == f"/runs/{run_a}/log"

    incident = runtime_quota.get_incident(conn, RT_A)
    assert incident["state"] == "open"
    assert incident["escalation_todo_id"] == todo.id
    assert incident["failure_class"] == "rate_limited"  # latest observation
    assert incident["run_id"] == run_b


def test_escalation_carries_workflow_and_step_for_resume(env):
    """P3: the provider-limit card knows which step to retry after resume."""
    conn = env
    task = tasks_service.create(conn, title="alpha", assignee="qa-alpha")
    stamp = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        " started_at) VALUES ('R-STEP','qa-alpha',?,'running','W-STEP','S1',?)",
        (task["id"], stamp))
    conn.commit()
    assert runs_service.set_status(
        conn, "R-STEP", "failed", ended_at=now_iso(),
        failure_class="quota_exhausted",
        failure_log_tail_ref=_log_ref("R-STEP"),
        from_statuses=("running",))

    todo = _open_blocker_todos(conn)[0]
    incident = todo.context["runtime_quota_incident"]
    assert incident["runtime_id"] == RT_A
    assert incident["workflow_id"] == "W-STEP"
    assert incident["step_id"] == "S1"


def test_new_incident_after_success_creates_a_new_card(env):
    conn = env
    task = tasks_service.create(conn, title="alpha", assignee="qa-alpha")
    _fail_run(conn, role="qa-alpha", task_id=task["id"],
              failure_class="quota_exhausted")
    first = _open_blocker_todos(conn)[0]

    success = runs_service.create_run(conn, "qa-alpha", task["id"])
    runs_service.set_status(conn, success["id"], "running",
                            from_statuses=("created",))
    runs_service.set_status(conn, success["id"], "completed",
                            ended_at=(datetime.now(timezone.utc)
                                      + timedelta(seconds=1)).isoformat(),
                            from_statuses=("running",))
    assert runtime_quota.get_incident(conn, RT_A)["state"] == "closed"
    # A successful run means the provider recovered: the old escalation card
    # is resolved instead of lingering as a stale inbox item.
    assert human_todos.get(conn, first.id).state is \
        human_todos.HumanTodoState.RESOLVED

    _fail_run(conn, role="qa-alpha", task_id=task["id"],
              failure_class="quota_exhausted")
    todos = _open_blocker_todos(conn)
    # The new incident opens its own card; only the current card remains open.
    assert len(todos) == 1
    assert todos[0].id != first.id


# ---------------------------------------------------------------------------
# Manual resume
# ---------------------------------------------------------------------------

def test_manual_resume_clears_only_that_runtime(env, monkeypatch):
    conn = env
    task_a = tasks_service.create(conn, title="alpha", assignee="qa-alpha")
    task_b = tasks_service.create(conn, title="beta", assignee="qa-beta")
    _fail_run(conn, role="qa-alpha", task_id=task_a["id"],
              failure_class="quota_exhausted")
    _fail_run(conn, role="qa-beta", task_id=task_b["id"],
              failure_class="rate_limited")
    todo = next(t for t in _open_blocker_todos(conn)
                if t.context.get("runtime_quota_incident", {}).get(
                    "runtime_id") == RT_A)
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", True)

    result = runtime_quota.resume_runtime(
        conn, RT_A, actor="human", reason="provider recovered")
    assert result["scope"] == policy.SCOPE_RUNTIME
    assert result["scope_key"] == RT_A
    assert result["resumed"] is True
    assert result["resolved_escalation_todo_id"] == todo.id

    assert policy.evaluate(conn, task_a, "qa-alpha", audit=False).outcome == (
        policy.OUTCOME_ALLOW)
    # The other runtime's circuit is untouched.
    assert policy.evaluate(conn, task_b, "qa-beta", audit=False).outcome == (
        policy.OUTCOME_CIRCUIT_OPEN)
    assert runtime_quota.get_incident(conn, RT_B)["state"] == "open"
    # The escalation card is resolved by the human resume.
    assert human_todos.get(conn, todo.id).state is \
        human_todos.HumanTodoState.RESOLVED

    assert governance.tick(conn, dispatch=True)["woken"] == 1
    assert _created_runs(conn, task_a["id"]) == 1
    assert _created_runs(conn, task_b["id"]) == 0

    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE action='dispatch.circuit_cleared' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    assert f'"scope_key": "{RT_A}"' in audit["payload_json"]
    assert '"cleared_by": "human"' in audit["payload_json"]


def test_resume_resolves_stale_provider_cards_from_older_incidents(env):
    """f8bf126f production: old incident cards outlive the current incident."""
    conn = env
    task_a = tasks_service.create(conn, title="alpha old", assignee="qa-alpha")
    task_b = tasks_service.create(conn, title="beta", assignee="qa-beta")
    _fail_run(conn, role="qa-alpha", task_id=task_a["id"],
              failure_class="quota_exhausted")
    _fail_run(conn, role="qa-beta", task_id=task_b["id"],
              failure_class="rate_limited")

    from anvil.services import blocker_escalation
    stale = []
    for index, task in enumerate((task_a, task_a), start=1):
        result = blocker_escalation.escalate(
            conn, task["id"], sender="system",
            reason=f"runtime {RT_A} paused: provider quota_exhausted",
            level="l2", failure_class="quota_exhausted",
            run_id=f"old-{index}", require_evidence=False,
            fingerprint=f"provider_limit:{RT_A}:old-{index}",
            extra_context={"runtime_quota_incident": {
                "runtime_id": RT_A,
                "failure_class": "quota_exhausted",
                "run_id": f"old-{index}",
                "task_id": task["id"],
            }})
        stale.append(result["todo_id"])
    assert len(_open_blocker_todos(conn)) == 4  # 2 current + 2 stale

    result = runtime_quota.resume_runtime(
        conn, RT_A, actor="human", reason="provider recovered")
    assert result["resumed"] is True

    open_todos = _open_blocker_todos(conn)
    assert [t.id for t in open_todos] == [
        t.id for t in open_todos
        if t.context.get("runtime_quota_incident", {}).get("runtime_id") != RT_A]
    for todo_id in stale:
        todo = human_todos.get(conn, todo_id)
        assert todo.state is human_todos.HumanTodoState.RESOLVED
        assert todo.resolved_by == "human"
    # Other runtimes' cards are untouched.
    beta_card = next(t for t in open_todos
                     if t.context["runtime_quota_incident"]["runtime_id"] == RT_B)
    assert beta_card.state is human_todos.HumanTodoState.OPEN


def test_new_incident_supersedes_older_open_provider_card(env, monkeypatch):
    conn = env
    monkeypatch.setattr(config, "DISPATCH_QUOTA_COOLDOWN_SECONDS", 60.0)
    task_a = tasks_service.create(conn, title="alpha one", assignee="qa-alpha")
    task_b = tasks_service.create(conn, title="alpha two", assignee="qa-alpha")
    base = datetime.now(timezone.utc)
    runtime_quota.observe_provider_failure(
        conn, task_id=task_a["id"], role="qa-alpha", run_id="r1",
        failure_class="quota_exhausted",
        failure_log_tail_ref=_log_ref("r1"), now=base)
    first = _open_blocker_todos(conn)[0]
    assert runtime_quota.get_incident(conn, RT_A)["escalation_todo_id"] == first.id

    runtime_quota.observe_provider_failure(
        conn, task_id=task_b["id"], role="qa-alpha", run_id="r2",
        failure_class="quota_exhausted",
        failure_log_tail_ref=_log_ref("r2"),
        now=base + timedelta(seconds=120))

    todos = _open_blocker_todos(conn)
    assert len(todos) == 1
    current = todos[0]
    assert current.id != first.id
    old = human_todos.get(conn, first.id)
    assert old.state is human_todos.HumanTodoState.SUPERSEDED
    assert old.superseded_by == f"blocker::{current.object_id}::escalate"
    incident = runtime_quota.get_incident(conn, RT_A)
    assert incident["escalation_todo_id"] == current.id


def test_manual_resume_does_not_clear_task_role_resets(env):
    conn = env
    task = tasks_service.create(conn, title="flaky", assignee="qa-beta")
    _seed_failed_runs(conn, task["id"], "qa-beta", count=3)
    policy.clear(conn, task["id"], "qa-beta", actor="human")
    conn.execute(
        "INSERT INTO dispatch_circuit_resets "
        "(scope, scope_key, cleared_at, cleared_by, reason) "
        "VALUES ('runtime', ?, ?, 'human', 'seed')",
        (RT_A, now_iso()))
    conn.commit()

    runtime_quota.resume_runtime(conn, RT_A, actor="human", reason="resume")
    rows = conn.execute(
        "SELECT scope, scope_key FROM dispatch_circuit_resets "
        "WHERE scope='task_role'").fetchall()
    assert [(r["scope"], r["scope_key"]) for r in rows] == [
        ("task_role", f"{task['id']}::qa-beta")]


# ---------------------------------------------------------------------------
# Automatic cool-down and observability
# ---------------------------------------------------------------------------

def test_cooldown_clears_the_runtime_circuit_without_manual_action(env,
                                                                   monkeypatch):
    conn = env
    task = tasks_service.create(conn, title="alpha", assignee="qa-alpha")
    monkeypatch.setattr(config, "DISPATCH_QUOTA_COOLDOWN_SECONDS", 60.0)
    _fail_run(conn, role="qa-alpha", task_id=task["id"],
              failure_class="quota_exhausted")

    now = datetime.now(timezone.utc)
    assert policy.evaluate(conn, task, "qa-alpha", now=now, audit=False).outcome == (
        policy.OUTCOME_PAUSED_BY_QUOTA)
    later = now + timedelta(seconds=61)
    decision = policy.evaluate(conn, task, "qa-alpha", now=later, audit=False)
    assert decision.outcome == policy.OUTCOME_ALLOW
    assert runtime_quota.incident_is_active(
        conn, runtime_quota.get_incident(conn, RT_A), later) is False
    status = policy.runtime_circuits(conn, now=later)
    entry = next(c for c in status["circuits"] if c["scope_key"] == RT_A)
    assert entry["state"] == "closed"


def test_runtime_circuits_expose_incident_and_escalation(env):
    conn = env
    task = tasks_service.create(conn, title="alpha", assignee="qa-alpha")
    run_id = _fail_run(conn, role="qa-alpha", task_id=task["id"],
                       failure_class="quota_exhausted")
    status = policy.runtime_circuits(conn)
    entry = next(c for c in status["circuits"] if c["scope_key"] == RT_A)
    assert entry["state"] == "open"
    assert entry["scope"] == policy.SCOPE_RUNTIME
    assert entry["failure_class"] == "quota_exhausted"
    assert entry["run_id"] == run_id
    assert entry["log_tail_ref"]["run_id"] == run_id
    assert entry["opened_at"] and entry["open_until"]
    assert entry["last_escalation_todo_id"]
    todo = human_todos.get(conn, entry["last_escalation_todo_id"])
    assert todo is not None and todo.state is human_todos.HumanTodoState.OPEN
    # Closed runtimes are listed too, for a complete status surface.
    beta = next(c for c in status["circuits"] if c["scope_key"] == RT_B)
    assert beta["state"] == "closed"
