"""Phase 1 recovery regressions (f8bf126f diagnosis).

Covers:
* unified transactional admission for step-less runs (governance._wake,
  mention reply/resume/create, replies._create_run) with reuse/coalesce;
* provider runtime quota circuit constraining workflow/mention/reply dispatch;
* bounded TTL reaper for idle suspended step-less runs on active tasks;
* non-delegation starvation visibility and unassigned observe_gate.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import dispatch_policy as policy
from anvil.services import governance
from anvil.services import mention_wake
from anvil.services import replies
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import starvation as starvation_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.util import jloads, now_iso

RT = "rt-recovery"


class _Orch:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload=None):
        self.calls.append((run_id, event))

    def resume_review(self, *a, **kw):
        return False


def _role(conn, slug: str, *, max_parallel: int = 2,
          runtime: str = RT) -> None:
    roles_service.create(conn, slug=slug, display_name=slug.upper(), definition={
        "runtime": {"id": runtime},
        "concurrency": {"max_parallel": max_parallel},
        "workspace": {"repos": []},
    })


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for name in ("DATA_DIR", "AGENTS_DIR", "TASK_WORKSPACES_DIR", "SANDBOX_DIR"):
        if hasattr(config, name):
            monkeypatch.setattr(config, name, data / name.lower())
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", False)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "recovery.db"))
    _role(conn, "dev")
    _role(conn, "pm")
    yield conn
    conn.close()


def _task(conn, tid: str, **kw):
    kw.setdefault("title", tid)
    return tasks_service.create(conn, id=tid, **kw)


def _wf(conn, tid: str, role: str = "dev"):
    return workflow_service.create_workflow(
        conn, tid, {"steps": [{"id": "S1", "title": "slice", "role": role}]})


def _task_row(conn, tid: str) -> dict:
    return dict(conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())


def _wf_row(conn, wid: str) -> dict:
    return dict(conn.execute("SELECT * FROM workflows WHERE id=?", (wid,)).fetchone())


def _nonterminal_runs(conn, tid: str, role: str = "dev") -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM runs WHERE task_id=? AND role_slug=? AND status NOT IN "
        "('completed','failed','abandoned') ORDER BY rowid", (tid, role))]


def _fail_provider_run(conn, *, task_id: str = "T-FAIL", role: str = "dev",
                       failure_class: str = "quota_exhausted") -> str:
    _task(conn, task_id, assignee=role)
    run = runs_service.create_run(conn, role, task_id)
    assert runs_service.set_status(
        conn, run["id"], "running", from_statuses=("created",))
    assert runs_service.set_status(
        conn, run["id"], "failed", ended_at=now_iso(),
        failure_class=failure_class, from_statuses=("running",))
    return run["id"]


# ---------------------------------------------------------------------------
# Admission: _wake itself + one non-terminal step-less run
# ---------------------------------------------------------------------------

def test_wake_consults_governance_and_does_not_duplicate(env):
    conn = env
    _task(conn, "T-WAKE", assignee="dev")

    governance.set_freeze(conn, True)
    assert governance._wake(conn, "dev", "T-WAKE") is False
    conn.commit()
    assert _nonterminal_runs(conn, "T-WAKE") == []
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-WAKE' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    assert "freeze" in jloads(audit["payload_json"], {})["reason"]

    governance.set_freeze(conn, False)
    assert governance._wake(conn, "dev", "T-WAKE") is True
    assert governance._wake(conn, "dev", "T-WAKE") is False
    conn.commit()
    assert len(_nonterminal_runs(conn, "T-WAKE")) == 1


def test_wake_reuses_existing_suspended_step_less_run(env):
    conn = env
    _task(conn, "T-SUSP", assignee="dev")
    run = runs_service.create_run(
        conn, "dev", "T-SUSP", stage="reply", origin="mention")
    runs_service.set_status(
        conn, run["id"], "suspended", suspend_kind=runs_service.SUSPEND_IDLE,
        from_statuses=("created",))
    assert governance._wake(conn, "dev", "T-SUSP") is False
    conn.commit()
    assert len(_nonterminal_runs(conn, "T-SUSP")) == 1


# ---------------------------------------------------------------------------
# Admission: mention reply/resume/create, replies._create_run
# ---------------------------------------------------------------------------

def test_mention_reply_creation_blocked_by_freeze_has_reason(env):
    conn = env
    _task(conn, "T-MENT", assignee="dev")
    wid = _wf(conn, "T-MENT")["id"]
    governance.set_freeze(conn, True)
    orch = _Orch()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MENT"), "dev", "请处理",
        "human", _wf_row(conn, wid)) is False
    conn.commit()
    assert _nonterminal_runs(conn, "T-MENT") == []
    assert orch.calls == []
    row = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-MENT' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None
    payload = jloads(row["payload_json"], {})
    assert "freeze" in payload["reason"]


def test_mention_creation_reuses_existing_reply_run(env):
    conn = env
    _task(conn, "T-COALESCE", assignee="dev")
    wid = _wf(conn, "T-COALESCE")["id"]
    orch = _Orch()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-COALESCE"), "dev", "第一条",
        "human", _wf_row(conn, wid)) is True
    runs = _nonterminal_runs(conn, "T-COALESCE")
    assert len(runs) == 1
    run_id = runs[0]["id"]
    runs_service.set_status(
        conn, run_id, "suspended", suspend_kind=runs_service.SUSPEND_IDLE,
        from_statuses=("created",))
    orch.calls.clear()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-COALESCE"), "dev", "第二条",
        "human", _wf_row(conn, wid)) is True
    runs = _nonterminal_runs(conn, "T-COALESCE")
    assert [r["id"] for r in runs] == [run_id]
    assert orch.calls == [(run_id, "resume")]


def test_mention_defers_reusing_running_step_run_without_reply_run(env):
    """A5b: a running step run is left alone; no second step-less run."""
    conn = env
    _task(conn, "T-RSTEP", assignee="dev")
    wid = _wf(conn, "T-RSTEP")["id"]
    run = runs_service.create_run(
        conn, "dev", "T-RSTEP", workflow_id=wid, step_id="S1", origin="step")
    assert runs_service.set_status(
        conn, run["id"], "running", from_statuses=("created",))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id=? "
        "WHERE workflow_id=? AND step_id='S1'", (run["id"], wid))
    conn.commit()
    orch = _Orch()
    outcome: dict = {}
    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-RSTEP"), "dev",
        "请补充说明", "human", _wf_row(conn, wid), outcome=outcome)
    assert woke is False
    assert outcome["status"] == "deferred"
    assert outcome["reason"] == "target_step_running"
    assert outcome["run_id"] == run["id"]
    assert orch.calls == []
    runs = _nonterminal_runs(conn, "T-RSTEP")
    assert [r["id"] for r in runs] == [run["id"]]
    assert runs[0]["step_id"] == "S1"


def test_replies_create_reuses_existing_reply_run_and_blocks_governance(env):
    conn = env
    _task(conn, "T-REP", assignee="dev")
    wid = _wf(conn, "T-REP")["id"]
    addr = {"task_id": "T-REP", "workflow_id": wid, "slice_id": "S1",
            "stage": "work"}
    first = replies.create_reply_run(
        conn, task_id="T-REP", target_role="dev", reply_scope="slice",
        source_address=addr, target_address=addr, message="第一条",
        allow_temporary=True)
    run_id = first["run"]["id"]
    second = replies.create_reply_run(
        conn, task_id="T-REP", target_role="dev", reply_scope="slice",
        source_address=addr, target_address=addr, message="第二条",
        allow_temporary=True)
    assert second["run"]["id"] == run_id
    runs = _nonterminal_runs(conn, "T-REP")
    assert len(runs) == 1
    assert "第二条" in (runs[0]["wake_note"] or "")

    # A frozen environment rejects a fresh reply run with an explicit reason.
    _task(conn, "T-REP2", assignee="dev")
    wid2 = _wf(conn, "T-REP2")["id"]
    addr2 = {"task_id": "T-REP2", "workflow_id": wid2, "slice_id": "S1",
             "stage": "work"}
    governance.set_freeze(conn, True)
    with pytest.raises(replies.ReplyBlocked) as raised:
        replies.create_reply_run(
            conn, task_id="T-REP2", target_role="dev", reply_scope="slice",
            source_address=addr2, target_address=addr2, message="x",
            allow_temporary=True)
    assert "freeze" in str(raised.value)
    assert _nonterminal_runs(conn, "T-REP2") == []


# ---------------------------------------------------------------------------
# Provider runtime quota circuit constrains dispatch
# ---------------------------------------------------------------------------

def test_provider_circuit_blocks_workflow_step_even_in_shadow(env, monkeypatch):
    conn = env
    _fail_provider_run(conn)
    _task(conn, "T-WF", assignee="dev")
    wf = _wf(conn, "T-WF")
    assert config.DISPATCH_CIRCUIT_BREAKER is False
    decision = policy.evaluate(conn, _task_row(conn, "T-WF"), "dev", audit=False)
    assert decision.outcome == policy.OUTCOME_PAUSED_BY_QUOTA

    started: list = []
    result = workflow_service.advance(
        conn, wf["id"], starter=lambda *a: started.append(a) or {"id": "R-X"})
    assert result["started"] == []
    assert started == []
    step = conn.execute(
        "SELECT status FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wf["id"],)).fetchone()
    assert step["status"] == "pending"
    events = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='dispatch.deferred' "
        "AND task_id='T-WF' AND step_id='S1'").fetchall()
    assert len(events) == 1
    payload = jloads(events[0]["payload_json"], {})
    assert payload["reason"] == policy.OUTCOME_PAUSED_BY_QUOTA
    assert payload["scope"] == policy.SCOPE_RUNTIME

    # The same deferred reason is not spammed every advance tick.
    workflow_service.advance(
        conn, wf["id"], starter=lambda *a: started.append(a) or {"id": "R-X"})
    again = conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE event_type='dispatch.deferred' "
        "AND task_id='T-WF' AND step_id='S1'").fetchone()["n"]
    assert again == 1


def test_provider_circuit_blocks_mention_and_reply_dispatch(env):
    conn = env
    _fail_provider_run(conn)
    _task(conn, "T-MQ", assignee="dev")
    wid = _wf(conn, "T-MQ")["id"]
    orch = _Orch()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MQ"), "dev", "请处理",
        "human", _wf_row(conn, wid)) is False
    conn.commit()
    assert _nonterminal_runs(conn, "T-MQ") == []
    assert orch.calls == []
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-MQ' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    payload = jloads(audit["payload_json"], {})
    assert payload["outcome"] == policy.OUTCOME_PAUSED_BY_QUOTA
    assert payload["scope"] == policy.SCOPE_RUNTIME

    addr = {"task_id": "T-MQ", "workflow_id": wid, "slice_id": "S1",
            "stage": "work"}
    with pytest.raises(replies.ReplyBlocked) as raised:
        replies.create_reply_run(
            conn, task_id="T-MQ", target_role="dev", reply_scope="slice",
            source_address=addr, target_address=addr, message="回复",
            allow_temporary=True)
    assert "quota" in str(raised.value) or "paused" in str(raised.value)
    assert _nonterminal_runs(conn, "T-MQ") == []


def test_provider_circuit_blocks_suspended_mention_resume(env):
    conn = env
    _fail_provider_run(conn)
    _task(conn, "T-RESUME", assignee="dev")
    run = runs_service.create_run(
        conn, "dev", "T-RESUME", stage="reply", origin="mention")
    runs_service.set_status(
        conn, run["id"], "suspended", suspend_kind=runs_service.SUSPEND_IDLE,
        from_statuses=("created",))
    orch = _Orch()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-RESUME"), "dev", "继续",
        "human", None) is False
    assert orch.calls == []
    assert _nonterminal_runs(conn, "T-RESUME")[0]["status"] == "suspended"


def test_transient_task_role_circuit_still_shadowed_without_flag(env):
    conn = env
    _task(conn, "T-TRANSIENT", assignee="dev")
    stamp = datetime.now(timezone.utc)
    for i in range(3):
        at = (stamp - timedelta(minutes=i + 1)).isoformat()
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
            "started_at, ended_at) VALUES (?,?,?,'failed','agent_exit_1',?,?)",
            (f"R-T{i}", "dev", "T-TRANSIENT", at, at))
    conn.commit()
    assert config.DISPATCH_CIRCUIT_BREAKER is False
    decision = policy.evaluate(
        conn, _task_row(conn, "T-TRANSIENT"), "dev", audit=False)
    assert decision.outcome == policy.OUTCOME_CIRCUIT_OPEN
    assert policy.should_block(decision) is False
    assert governance._wake(conn, "dev", "T-TRANSIENT") is True
    conn.commit()
    assert len(_nonterminal_runs(conn, "T-TRANSIENT")) == 1


# ---------------------------------------------------------------------------
# Idle suspended step-less run reaper
# ---------------------------------------------------------------------------

def test_reaper_abandons_only_old_idle_step_less_runs(env, monkeypatch):
    from anvil.scheduler import Scheduler

    conn = env
    _task(conn, "T-ACTIVE")
    _task(conn, "T-DONE")
    conn.execute("UPDATE tasks SET status='done' WHERE id='T-DONE'")
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    recent = now_iso()

    def seed(rid, *, task="T-ACTIVE", status="suspended",
             suspend_kind="idle", step_id=None, workflow_id=None,
             origin="mention", started_at=old, stage=None):
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, suspend_kind, "
            "step_id, workflow_id, origin, started_at, stage) "
            "VALUES (?, 'dev', ?, ?, ?, ?, ?, ?, ?, ?)",
            (rid, task, status, suspend_kind, step_id, workflow_id,
             origin, started_at, stage))
        conn.commit()

    seed("R-OLD-MENTION")
    seed("R-OLD-REPLY", stage="reply", origin=None)
    seed("R-RECENT", started_at=recent)
    seed("R-WAITING", suspend_kind="waiting_human")
    seed("R-CLARIFY", origin="clarify")
    seed("R-STEP", step_id="S1", workflow_id="W1")
    seed("R-OTHER-TASK", task="T-DONE")
    seed("R-RUNNING", status="running", suspend_kind=None)

    sched = Scheduler(":memory:", _Orch())
    n = sched._reap_idle_suspended_runs(conn, now=now_iso())
    conn.commit()
    assert n == 2
    status = {r["id"]: r["status"] for r in conn.execute(
        "SELECT id, status FROM runs").fetchall()}
    assert status["R-OLD-MENTION"] == "abandoned"
    assert status["R-OLD-REPLY"] == "abandoned"
    assert status["R-RECENT"] == "suspended"
    assert status["R-WAITING"] == "suspended"
    assert status["R-CLARIFY"] == "suspended"
    assert status["R-STEP"] == "suspended"
    assert status["R-OTHER-TASK"] == "suspended"
    assert status["R-RUNNING"] == "running"
    # Never physically deleted.
    assert conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"] == 8


# ---------------------------------------------------------------------------
# Starvation visibility (non-delegation + unassigned observe_gate)
# ---------------------------------------------------------------------------

def test_non_delegation_starvation_alerts_and_unassigned_observes_gate(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "STARVATION_ALERT_SECONDS", 120)
    conn = connect(str(tmp_path / "starve.db"))
    try:
        _role(conn, "blocked", max_parallel=0)
        _role(conn, "pm")
        _task(conn, "T-PLAIN", assignee="blocked", planner="pm")

        governance.tick(conn, dispatch=True)
        rec = starvation_service.get(conn, "T-PLAIN")
        assert rec is not None
        assert "blocked" in rec["reason"]
        old = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
        conn.execute("UPDATE task_starvation SET first_seen_at=? WHERE task_id=?",
                     (old, "T-PLAIN"))
        conn.execute("UPDATE task_blockage SET first_seen_at=? WHERE task_id=?",
                     (old, "T-PLAIN"))
        conn.commit()
        governance.tick(conn, dispatch=True)
        rec = starvation_service.get(conn, "T-PLAIN")
        assert rec["alerted_at"] is not None
        targets = {
            jloads(r["payload_json"], {}).get("target")
            for r in conn.execute(
                "SELECT payload_json FROM activities WHERE task_id='T-PLAIN' "
                "AND kind='mention'").fetchall()
        }
        assert "pm" in targets and "blocked" in targets

        # Unassigned task with no eligible agent still records observe_gate.
        conn.execute(
            "UPDATE roles SET definition_json=? "
            "WHERE slug IN ('blocked','pm')",
            ('{"concurrency": {"max_parallel": 0}}',))
        conn.commit()
        _task(conn, "T-UNASSIGNED")
        governance.tick(conn, dispatch=True)
        unassigned = starvation_service.get(conn, "T-UNASSIGNED")
        assert unassigned is not None
        assert "no eligible" in unassigned["reason"]
    finally:
        conn.close()
