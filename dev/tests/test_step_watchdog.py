"""停滞看门狗：挂起步骤超时唤醒；超过上限判失败。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import workflow as wf_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


class _Orch:
    def __init__(self):
        self.pumped = []

    def pump(self, db_path, run_id, event, payload):
        self.pumped.append((run_id, event))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 60)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 6)
    db_path = str(tmp_path / "t.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conn.execute("INSERT INTO runs (id, role_slug, task_id, status, started_at) "
                 "VALUES ('R1','dev','T1','suspended',?)", (old,))
    conn.execute("UPDATE workflow_steps SET status='running', run_id='R1', started_at=? "
                 "WHERE workflow_id=? AND step_id='S1'", (old, wf["id"]))
    conn.execute("INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
                 "VALUES ('T1','dev','comment','{}',?)", (old,))
    conn.commit()
    orch = _Orch()
    return conn, Scheduler(db_path, orch), orch, wf["id"]


def _add_context_return(conn, *, age_seconds: int = 0) -> None:
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
        "context_return_context_key, context_return_run_id, "
        "context_return_after_turn, context_return_last_attempt_at) "
        "VALUES ('R-TMP','qa','T1','suspended',?,'T1::slice::x','R1',1,?)",
        (stamp, stamp))
    conn.commit()


def test_nudge_suspended_step(env):
    conn, sched, orch, wid = env
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]
    row = conn.execute("SELECT nudge_count FROM workflow_steps WHERE workflow_id=?",
                       (wid,)).fetchone()
    assert row["nudge_count"] == 1


def test_idle_suspended_step_uses_short_nudge_window(env, monkeypatch):
    """agent 结束 turn 但步骤未提交：30 秒后补继续，不等 10 分钟。"""
    conn, sched, orch, wid = env
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 600)
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 30)
    recent = (datetime.now(timezone.utc) - timedelta(seconds=31)).isoformat()
    conn.execute("UPDATE runs SET suspend_kind='idle', started_at=? WHERE id='R1'",
                 (recent,))
    conn.execute("UPDATE workflow_steps SET started_at=? "
                 "WHERE workflow_id=? AND step_id='S1'", (recent, wid))
    conn.commit()
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]


def test_nudge_skips_live_context_return(env):
    """新 arm 的回切标记仍应阻塞看门狗。"""
    conn, sched, orch, wid = env
    _add_context_return(conn)
    sched._nudge_stalled(conn)
    assert orch.pumped == []
    row = conn.execute("SELECT nudge_count FROM workflow_steps WHERE workflow_id=?",
                       (wid,)).fetchone()
    assert row["nudge_count"] == 0


def test_nudge_resumes_after_context_return_expires(env):
    """标记超过 TTL 后不再阻塞，nudge_count 必须能递增。"""
    conn, sched, orch, wid = env
    _add_context_return(
        conn, age_seconds=int(config.CONTEXT_RETURN_MAX_WAIT_SECONDS) + 60)
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]
    row = conn.execute("SELECT nudge_count FROM workflow_steps WHERE workflow_id=?",
                       (wid,)).fetchone()
    assert row["nudge_count"] == 1
    marker = conn.execute(
        "SELECT context_return_after_turn, context_returned_at FROM runs "
        "WHERE id='R-TMP'").fetchone()
    assert marker["context_return_after_turn"] == 0
    assert marker["context_returned_at"]


def test_reap_orphaned_suspended_step_run_clears_inbound(env):
    """step 已重排但 run 仍 suspended：回收孤儿 run 并清掉指向它的回切标记。"""
    conn, sched, orch, wid = env
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,started_at) "
        "VALUES ('R-ORPH','dev','T1','suspended',?,'S1',?)", (wid, now))
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,started_at,"
        "context_return_context_key,context_return_run_id,"
        "context_return_after_turn,context_return_last_attempt_at) "
        "VALUES ('R-TMP','qa','T1','suspended',?,'K','R-ORPH',1,?)", (now, now))
    conn.commit()

    sched._reap_orphaned_step_runs(conn)

    orphan = conn.execute("SELECT status FROM runs WHERE id='R-ORPH'").fetchone()
    assert orphan["status"] == "failed"
    marker = conn.execute(
        "SELECT context_return_after_turn FROM runs WHERE id='R-TMP'").fetchone()
    assert marker["context_return_after_turn"] == 0


def test_nudge_skips_step_waiting_for_human(env):
    """合法的 HITL 等待不自动重试；human 回复后由 mention 端点唤醒。"""
    from anvil.services import tasks as tasks_service

    conn, sched, orch, wid = env
    tasks_service.mention(conn, "T1", "dev", "human", "请确认审计口径",
                          need_reply=True)
    conn.commit()
    sched._nudge_stalled(conn)
    assert orch.pumped == []


def test_nudge_resumes_after_human_replied(env):
    from anvil.services import tasks as tasks_service

    conn, sched, orch, wid = env
    tasks_service.mention(conn, "T1", "dev", "human", "请确认审计口径",
                          need_reply=True)
    tasks_service.comment(conn, "T1", "human", "同意，按 strict 口径")
    conn.commit()
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]


def test_nudge_skips_step_waiting_for_busy_role(env):
    """等待另一个角色响应，且对方正在运行 → 不打断等待。"""
    from anvil.services import tasks as tasks_service

    conn, sched, orch, wid = env
    tasks_service.mention(conn, "T1", "dev", "tester", "请复核 S2")
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R-T', 'tester', 'T1', 'running', '2026-01-01T00:00:00')")
    conn.commit()
    sched._nudge_stalled(conn)
    assert orch.pumped == []


def test_nudge_resumes_when_target_role_is_idle(env):
    """对方不在运行（已空闲/失联）→ 等待方仍会被唤醒检查，避免永久等不到回复。"""
    from anvil.services import tasks as tasks_service

    conn, sched, orch, wid = env
    tasks_service.mention(conn, "T1", "dev", "tester", "请复核 S2")
    conn.commit()
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]


def test_nudge_reset_releases_step_lease(env):
    """run 已结束但步骤仍 running：重置 pending 时必须释放旧 lease。"""
    from anvil.services import leases

    conn, sched, orch, wid = env
    lease = leases.acquire(conn, "step", f"{wid}:S1", holder="dev")
    conn.execute(
        "UPDATE workflow_steps SET lease_id=?, fence_token=? WHERE workflow_id=?",
        (lease["id"], lease["fence"], wid))
    conn.execute("UPDATE runs SET status='completed' WHERE id='R1'")
    conn.commit()

    sched._nudge_stalled(conn)

    row = conn.execute(
        "SELECT status, lease_id FROM workflow_steps WHERE workflow_id=?", (wid,)).fetchone()
    assert row["status"] == "pending"
    assert row["lease_id"] is None
    lease_row = conn.execute("SELECT status FROM leases WHERE id=?",
                             (lease["id"],)).fetchone()
    assert lease_row["status"] == "released"


def test_nudge_limit_requeues_for_auto_recovery(env):
    """唤醒次数用完不 @human，而是进入自动恢复队列（指数退避后重跑）。"""
    conn, sched, orch, wid = env
    conn.execute("UPDATE workflow_steps SET nudge_count=3 WHERE workflow_id=?", (wid,))
    conn.commit()
    sched._nudge_stalled(conn)
    row = conn.execute(
        "SELECT status, failure_reason, recovery_count, next_retry_at "
        "FROM workflow_steps WHERE workflow_id=?", (wid,)).fetchone()
    assert row["status"] == "pending"
    # P3: the real failure class (step_stalled) is recorded, not the coarse
    # "environment" category.
    assert row["failure_reason"] == "step_stalled"
    assert row["recovery_count"] == 1
    assert row["next_retry_at"]
    assert conn.execute(
        "SELECT 1 FROM activities WHERE task_id='T1' AND kind='mention'").fetchone() is None


def test_nudge_limit_exhausted_fails_without_human(env, monkeypatch):
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 1)
    conn, sched, orch, wid = env
    conn.execute(
        "UPDATE workflow_steps SET nudge_count=3, recovery_count=1 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()
    sched._nudge_stalled(conn)
    row = conn.execute("SELECT status, failure_reason FROM workflow_steps WHERE workflow_id=?",
                       (wid,)).fetchone()
    assert row["status"] == "failed"
    # #370: 3 nudges + 1 recovery already spent 6 wake units, so the total
    # wake budget (not only the recovery attempt cap) is exhausted.
    assert row["failure_reason"] == "step_wake_budget_exhausted"
    assert conn.execute(
        "SELECT 1 FROM activities WHERE task_id='T1' AND kind='mention'").fetchone() is None


def _attach_run_log(conn, tmp_path, text: str) -> None:
    path = tmp_path / "watchdog-run.log"
    path.write_text(text + "\n", encoding="utf-8")
    conn.execute("UPDATE runs SET log_path=? WHERE id='R1'", (str(path),))
    conn.commit()


def test_nudge_limit_prefers_persisted_provider_class(env, tmp_path):
    """The persisted class wins over both the transcript and mechanical stall."""
    conn, sched, orch, wid = env
    _attach_run_log(conn, tmp_path, "unrelated text")
    conn.execute("UPDATE runs SET failure_class='quota_exhausted' WHERE id='R1'")
    conn.execute(
        "UPDATE workflow_steps SET nudge_count=3, recovery_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    sched._nudge_stalled(conn)

    row = conn.execute(
        "SELECT status, failure_reason, next_retry_at, recovery_count, nudge_count, last_nudge_at "
        "FROM workflow_steps WHERE workflow_id=?", (wid,)).fetchone()
    assert row["status"] == "pending"
    assert row["failure_reason"] == "quota_exhausted"
    assert row["next_retry_at"]
    assert row["nudge_count"] == 0 and row["last_nudge_at"] is None
    # Unified recovery budgets provider retries like every other class (#470).
    assert row["recovery_count"] == 1
    # Provider-limit retry waits for its backoff window; no immediate nudge.
    assert orch.pumped == []


def test_wake_budget_limit_prefers_persisted_provider_class(env, tmp_path):
    conn, sched, orch, wid = env
    _attach_run_log(conn, tmp_path, "quota exhausted")
    conn.execute("UPDATE runs SET failure_class='rate_limited' WHERE id='R1'")
    conn.execute(
        "UPDATE workflow_steps SET recovery_count=2, nudge_count=0 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    sched._nudge_stalled(conn)

    row = conn.execute(
        "SELECT status, failure_reason, next_retry_at FROM workflow_steps "
        "WHERE workflow_id=?", (wid,)).fetchone()
    assert row["status"] == "pending"
    assert row["failure_reason"] == "rate_limited"
    assert row["next_retry_at"]


def test_stalled_step_without_provider_evidence_escalates_step_failure(
        env, tmp_path, monkeypatch):
    """P3: terminal step_stalled raises one non-blocking step_failure card."""
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", 20)
    monkeypatch.setattr(config, "AUTO_RECOVER_MAX_ATTEMPTS", 1)
    conn, sched, orch, wid = env
    _attach_run_log(conn, tmp_path, "plain crash: TypeError")
    # Nudges exhausted and the automatic recovery budget is spent, so the
    # step reaches its terminal ``failed`` state instead of being requeued.
    conn.execute(
        "UPDATE workflow_steps SET nudge_count=3, recovery_count=1 "
        "WHERE workflow_id=?", (wid,))
    conn.commit()

    sched._nudge_stalled(conn)

    todo = conn.execute(
        "SELECT * FROM human_todos WHERE source='step_failure'").fetchone()
    assert todo is not None
    assert todo["kind"] == "l2_request"
    assert todo["blocking"] == 0
    import json
    context = json.loads(todo["context"])
    assert context["workflow_id"] == wid
    assert context["step_id"] == "S1"


def _add_delegation(conn, wid: str, *, child_id: str = "C1",
                    status: str = "in_progress", age_seconds: int = 0) -> None:
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, parent_step_id, "
        "parent_workflow_id, parent_execution_no, assignee, created_at, updated_at) "
        "VALUES (?,?,?,'delegation','T1','S1',?,1,'qa',?,?)",
        (child_id, "委派子任务", status, wid, stamp, stamp))
    conn.commit()


def test_nudge_skips_step_waiting_for_delegation(env):
    """委派负责人在 todo/in_progress：父 step 合法休眠，不触发 nudge。"""
    conn, sched, orch, wid = env
    _add_delegation(conn, wid)
    sched._nudge_stalled(conn)
    assert orch.pumped == []
    row = conn.execute(
        "SELECT nudge_count FROM workflow_steps WHERE workflow_id=?", (wid,)).fetchone()
    assert row["nudge_count"] == 0


def test_nudge_wakes_step_when_delegation_review_pending(env):
    """委派已提交 in_review：等待权回到父 step，必须唤醒验收而不是继续静默。"""
    conn, sched, orch, wid = env
    _add_delegation(conn, wid, status="in_review")
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]
    note = conn.execute("SELECT wake_note FROM runs WHERE id='R1'").fetchone()["wake_note"]
    assert "delegation-accept" in note and "C1" in note


def test_nudge_resumes_after_delegation_wait_timeout(env, monkeypatch):
    """等待有界：超过 DELEGATION_WAIT_SECONDS 后恢复 nudge，由父 step 上报/求助。"""
    monkeypatch.setattr(config, "DELEGATION_WAIT_SECONDS", 60)
    conn, sched, orch, wid = env
    _add_delegation(conn, wid, age_seconds=120)
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]
    note = conn.execute("SELECT wake_note FROM runs WHERE id='R1'").fetchone()["wake_note"]
    assert "仍在等待委派" in note


def test_wait_state_none_after_delegation_done(env):
    conn, sched, orch, wid = env
    _add_delegation(conn, wid, status="done")
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]


def test_flush_wake_request_resumes_suspended_step(env):
    """scheduler 投递 step 唤醒请求：写 once 标记并 resume 对应 run。"""
    from anvil.services import wake as wake_service

    conn, sched, orch, wid = env
    req_id = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.submitted",
        note="[委派待验收] 子任务 C1 已提交")
    conn.commit()

    sched._flush_wake_requests(conn)

    assert orch.pumped == [("R1", "resume")]
    note = conn.execute("SELECT wake_note FROM runs WHERE id='R1'").fetchone()["wake_note"]
    assert "委派待验收" in note
    row = conn.execute("SELECT status FROM wake_requests WHERE id=?", (req_id,)).fetchone()
    assert row["status"] == "done"


def test_flush_wake_persists_note_while_waiting_human(env):
    """HITL wait must not resume the run, but the child result note is kept."""
    from anvil.services import tasks as tasks_service
    from anvil.services import wake as wake_service

    conn, sched, orch, wid = env
    tasks_service.mention(
        conn, "T1", "dev", "human", "请确认", step_id="S1", run_id="R1",
        need_reply=True, park=True)
    conn.commit()
    req_id = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.submitted", note="[委派待验收] C1 已提交")
    conn.commit()

    sched._flush_wake_requests(conn)

    assert orch.pumped == []
    row = conn.execute(
        "SELECT status, detail FROM wake_requests WHERE id=?", (req_id,)).fetchone()
    assert row["status"] == "done"
    assert "waiting for human" in row["detail"]
    note = conn.execute(
        "SELECT wake_note FROM runs WHERE id='R1'").fetchone()["wake_note"]
    assert "C1" in note


@pytest.mark.parametrize("loop_only", [False, True])
def test_flush_wake_requeues_step_in_retry_backoff(env, loop_only):
    """A wake must not be consumed when advance would skip on next_retry_at."""
    from anvil.services import wake as wake_service

    conn, sched, orch, wid = env
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    conn.execute(
        "UPDATE workflow_steps SET status='pending', run_id=NULL, "
        "next_retry_at=? WHERE workflow_id=? AND step_id='S1'",
        (future, wid))
    if loop_only:
        conn.execute("DELETE FROM workflow_steps WHERE workflow_id=?", (wid,))
        assert conn.execute("UPDATE workflow_slices SET slice_kind='loop_slice' "
                            "WHERE workflow_id=? AND slice_id='S1'", (wid,)).rowcount == 1
    conn.commit()
    req_id = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.submitted", note="[委派待验收] C1 已提交")
    conn.commit()

    sched._flush_wake_requests(conn)

    assert orch.pumped == []
    row = conn.execute(
        "SELECT status, attempts FROM wake_requests WHERE id=?",
        (req_id,)).fetchone()
    assert row["status"] == "pending"
    assert row["attempts"] == 1


def test_flush_wake_request_skips_finished_step(env):
    from anvil.services import wake as wake_service

    conn, sched, orch, wid = env
    conn.execute("UPDATE workflow_steps SET status='approved' WHERE workflow_id=?", (wid,))
    req_id = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.accepted", note="[委派已解除]")
    conn.commit()

    sched._flush_wake_requests(conn)

    assert orch.pumped == []
    row = conn.execute("SELECT status FROM wake_requests WHERE id=?", (req_id,)).fetchone()
    assert row["status"] == "skipped"


def test_flush_wake_request_creates_run_for_rejected_delegation(env):
    """打回后负责人没有活跃 run：scheduler 建 run 并投递返工提示。"""
    from anvil.services import wake as wake_service

    conn, sched, orch, wid = env
    now = now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO roles (slug,display_name,home_path,definition_json,"
        "created_at,updated_at,enabled) VALUES ('qa','QA','/tmp/qa','{}',?,?,1)",
        (now, now))
    conn.execute(
        "INSERT INTO tasks (id, title, status, type, parent_id, parent_step_id, "
        "assignee, created_at, updated_at) "
        "VALUES ('C2','返工子任务','in_progress','delegation','T1','S1','qa',?,?)",
        (now, now))
    conn.commit()
    req_id = wake_service.enqueue(
        conn, task_id="C2", role_slug="qa", reason="delegation.rejected",
        note="[委派打回] 缺少命令输出，请返工")
    conn.commit()

    sched._flush_wake_requests(conn)

    run = conn.execute(
        "SELECT id, status FROM runs WHERE task_id='C2' AND role_slug='qa'").fetchone()
    assert run is not None and run["status"] == "created"
    assert (run["id"], "wake") in orch.pumped
    note = conn.execute("SELECT wake_note FROM runs WHERE id=?", (run["id"],)).fetchone()
    assert "缺少命令输出" in note["wake_note"]


def test_reap_interrupted_subagents_for_non_running_run(env):
    """run 已 suspended/failed：残留 running 子代理必须收尾为 interrupted。"""
    conn, sched, orch, wid = env
    now = now_iso()
    conn.execute(
        "UPDATE runs SET status='suspended' WHERE id='R1'")
    conn.execute(
        "INSERT INTO run_subagents (id,run_id,role_slug,task_id,tool_use_id,"
        "status,started_at,updated_at) VALUES "
        "('S1','R1','dev','T1','tu-1','running',?,?)", (now, now))
    conn.commit()

    sched._reap_interrupted_subagents(conn)

    row = conn.execute(
        "SELECT status, interrupt_reason FROM run_subagents WHERE id='S1'").fetchone()
    assert row["status"] == "interrupted"
    assert row["interrupt_reason"] == "run_suspended"


def test_reap_interrupted_subagents_for_deleted_run(env):
    conn, sched, orch, wid = env
    now = now_iso()
    conn.execute(
        "INSERT INTO run_subagents (id,run_id,role_slug,task_id,tool_use_id,"
        "status,started_at,updated_at) VALUES "
        "('S2','R-MISSING','dev','T1','tu-2','running',?,?)", (now, now))
    conn.commit()

    sched._reap_interrupted_subagents(conn)

    row = conn.execute(
        "SELECT status, interrupt_reason FROM run_subagents WHERE id='S2'").fetchone()
    assert row["status"] == "interrupted"
    assert row["interrupt_reason"] == "run_deleted"


def test_running_subagent_does_not_suppress_step_nudge(env):
    """运行时 subagent 不属于等待关系：看门狗照常 nudge，状态机不得依赖它。"""
    conn, sched, orch, wid = env
    now = now_iso()
    conn.execute(
        "INSERT INTO run_subagents (id,run_id,role_slug,task_id,tool_use_id,"
        "status,started_at,updated_at) VALUES "
        "('S3','R1','dev','T1','tu-3','running',?,?)", (now, now))
    conn.commit()

    sched._nudge_stalled(conn)

    assert orch.pumped == [("R1", "resume")]


def _enqueue_step_wake(conn, wid, *, note="[委派待验收] 请处理"):
    from anvil.services import wake as wake_service
    req = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.submitted", note=note)
    conn.commit()
    return req


def test_wake_running_target_persists_note_and_retries(env):
    """目标 run 仍 running：note 必须先持久化，再重试到 suspended。"""
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET status='running' WHERE id='R1'")
    conn.commit()
    req = _enqueue_step_wake(conn, wid)

    sched._flush_wake_requests(conn)

    assert orch.pumped == []
    row = conn.execute("SELECT status, attempts FROM wake_requests WHERE id=?",
                       (req,)).fetchone()
    assert row["status"] == "pending" and row["attempts"] == 1
    note = conn.execute("SELECT wake_note FROM runs WHERE id='R1'").fetchone()["wake_note"]
    assert "委派待验收" in note

    conn.execute("UPDATE runs SET status='suspended' WHERE id='R1'")
    conn.commit()
    sched._flush_wake_requests(conn)
    assert ("R1", "resume") in orch.pumped
    row = conn.execute("SELECT status FROM wake_requests WHERE id=?", (req,)).fetchone()
    assert row["status"] == "done"


def test_wake_pump_failure_keeps_request_pending(env):
    """pump 失败：不能先标 done；保留 pending 供后续重试。"""
    for name, orch in (("pump", _FailingOrch()),):
        conn, sched0, _orch, wid = env
        sched = Scheduler(sched0.db_path, orch)
        req = _enqueue_step_wake(conn, wid, note=f"[委派待验收] {name}")
        sched._flush_wake_requests(conn)
        row = conn.execute("SELECT status FROM wake_requests WHERE id=?",
                           (req,)).fetchone()
        assert row["status"] == "pending"
        note = conn.execute(
            "SELECT wake_note FROM runs WHERE id='R1'").fetchone()["wake_note"]
        assert "委派待验收" in note


def test_wake_skips_closed_task_and_hitl_review(env):
    conn, sched, orch, wid = env
    req = _enqueue_step_wake(conn, wid)
    conn.execute("UPDATE tasks SET status='closed' WHERE id='T1'")
    conn.commit()
    sched._flush_wake_requests(conn)
    assert orch.pumped == []
    assert conn.execute("SELECT status FROM wake_requests WHERE id=?",
                        (req,)).fetchone()["status"] == "skipped"

    # 任务级 wake：reviewing run 不能被 resume 绕过 HITL。
    from anvil.services import wake as wake_service
    now = now_iso()
    conn.execute("INSERT OR IGNORE INTO roles (slug,display_name,home_path,"
                 "definition_json,created_at,updated_at,enabled) "
                 "VALUES ('dev','Dev','/tmp/dev','{}',?,?,1)", (now, now))
    conn.execute("INSERT INTO runs (id,role_slug,task_id,status,started_at) "
                 "VALUES ('R-HITL','dev','T1','reviewing',?)", (now,))
    conn.execute("UPDATE tasks SET status='in_review' WHERE id='T1'")
    conn.commit()
    req2 = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", reason="delegation.rejected",
        note="[委派打回] 返工")
    conn.commit()
    sched._flush_wake_requests(conn)
    assert ("R-HITL", "resume") not in orch.pumped
    assert conn.execute("SELECT status FROM wake_requests WHERE id=?",
                        (req2,)).fetchone()["status"] == "skipped"


def test_wake_run_missing_releases_lease(env):
    from anvil.services import leases, wake as wake_service

    conn, sched, orch, wid = env
    lease = leases.acquire(conn, "step", f"{wid}:S1", holder="dev")
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R-MISSING', "
        "lease_id=?, fence_token=? WHERE workflow_id=?",
        (lease["id"], lease["fence"], wid))
    conn.commit()
    req = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.submitted", note="[委派待验收]")
    conn.commit()

    sched._flush_wake_requests(conn)

    row = conn.execute(
        "SELECT status, run_id, lease_id FROM workflow_steps WHERE workflow_id=?",
        (wid,)).fetchone()
    # 重置后 advance 可能立即重新启动；关键是不能继续持有旧 lease/旧 run。
    assert row["run_id"] != "R-MISSING"
    assert row["lease_id"] != lease["id"]
    lease_row = conn.execute("SELECT status FROM leases WHERE id=?",
                             (lease["id"],)).fetchone()
    assert lease_row["status"] == "released"
    assert conn.execute("SELECT status FROM wake_requests WHERE id=?",
                        (req,)).fetchone()["status"] == "done"


class _FailingOrch:
    def pump(self, db_path, run_id, event, payload):
        raise RuntimeError("pump failed")


def test_wake_enqueue_updates_pending_note(env):
    from anvil.services import wake as wake_service

    conn, sched, orch, wid = env
    first = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.rejected", note="第一次 feedback")
    second = wake_service.enqueue(
        conn, task_id="T1", role_slug="dev", workflow_id=wid, step_id="S1",
        reason="delegation.rejected", note="第二次 feedback")
    conn.commit()
    assert first == second
    rows = conn.execute("SELECT note FROM wake_requests WHERE id=?", (first,)).fetchall()
    assert len(rows) == 1 and "第二次" in rows[0]["note"]


def test_watchdog_one_read_for_ineligible_runs(env):
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET status='running' WHERE id='R1'")
    conn.commit()
    trace = []
    conn.set_trace_callback(trace.append)
    try:
        sched._nudge_stalled(conn)
    finally:
        conn.set_trace_callback(None)
    assert not orch.pumped
    assert len(trace) == 1


@pytest.mark.parametrize("absent", ["workflow_steps", "workflow_slices"])
def test_watchdog_accepts_a_single_projection(env, absent):
    conn, sched, orch, wid = env
    conn.execute(f"DELETE FROM {absent} WHERE workflow_id=?", (wid,))
    conn.commit()
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]


@pytest.mark.parametrize("nudges,recoveries,reason", [
    (3, 0, "step_stalled"), (0, 2, "step_wake_budget_exhausted"),
])
def test_source_line_at_watchdog_cap_is_not_a_runtime_limit(
        env, tmp_path, nudges, recoveries, reason):
    conn, sched, _, wid = env
    _attach_run_log(conn, tmp_path,
                    '[tool_result] module.c:429\n429 修改记录 :\n[assistant] HTTP 429 TPD\n[result] usage={"tokens":429}')
    conn.execute("UPDATE workflow_steps SET nudge_count=?, recovery_count=? "
                 "WHERE workflow_id=?", (nudges, recoveries, wid))
    conn.commit()
    sched._nudge_stalled(conn)
    assert conn.execute("SELECT failure_reason FROM workflow_steps WHERE workflow_id=?",
                        (wid,)).fetchone()[0] == reason


@pytest.mark.parametrize("outcome,expected", [("completed", "completed"), ("failed", "interrupted")])
def test_background_agents_survive_turn_end_and_defer_only_their_idle_run(
        env, monkeypatch, outcome, expected):
    import json
    from unittest.mock import Mock
    from anvil.services.daemon import DaemonManager

    conn, sched, orch, wid = env
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 0)
    mgr = DaemonManager(sched.db_path, idle_release_minutes=15, rss_budget_mib=0)
    monkeypatch.setattr(sched, "_get_daemon", lambda: mgr)
    role = mgr._role("dev")
    role.current_run_id, role.current_task_id = "R1", "T1"
    messages = []
    monkeypatch.setattr(mgr, "_log", lambda _, text: messages.append(text))
    proc = role.proc = Mock(pid=1234567)
    proc.poll.return_value = None
    conn.execute("UPDATE runs SET status='running' WHERE id='R1'")
    conn.commit()
    monkeypatch.setattr(mgr, "_role_rss_bytes", lambda *a, **kw: 0)
    recycle = Mock()
    monkeypatch.setattr(mgr, "_recycle_process_locked", recycle)

    def stream():
        yield json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Agent",
             "input": {"run_in_background": True}}]}}).encode()
        yield json.dumps({"type": "user", "tool_use_result": {
            "status": "async_launched", "agentId": "agent-a"},
            "message": {"content": [{"type": "tool_result", "tool_use_id": "a"}]}}).encode()
        yield b'{"type":"system","subtype":"task_started","task_type":"local_agent","task_id":"b"}'
        yield b'{"type":"result","is_error":false,"result":"waiting"}'
        assert conn.execute("SELECT suspend_kind FROM runs WHERE id='R1'").fetchone()[0] == "idle"
        mgr._scan_idle_roles(now=role.last_active + 960)
        recycle.assert_not_called()
        assert mgr.waiting_for_background_agents("dev", "R1")
        sched._reap_interrupted_subagents(conn)
        row = conn.execute("SELECT status,result_summary FROM run_subagents "
                           "WHERE run_id='R1' AND tool_use_id='a'").fetchone()
        assert tuple(row) == ("running", None)
        sched._nudge_stalled(conn)
        assert not orch.pumped
        yield b'{"type":"system","subtype":"task_notification","task_id":"b","status":"failed"}'
        sched._nudge_stalled(conn)
        assert not orch.pumped
        assert conn.execute("SELECT nudge_count FROM workflow_steps WHERE workflow_id=?",
                            (wid,)).fetchone()[0] == 0
        yield json.dumps({"type": "system", "subtype": "task_notification",
                          "task_id": "agent-a", "status": outcome,
                          "summary": "received output"}).encode()
        row = conn.execute("SELECT status,result_summary FROM run_subagents "
                           "WHERE run_id='R1' AND tool_use_id='a'").fetchone()
        assert tuple(row) == (expected, "received output")
        sched._nudge_stalled(conn)
        role.proc = None

    proc.stdout = stream()
    proc.wait.return_value = 0
    mgr._reader_loop(role)
    assert not proc.terminate.called, "\n".join(messages)
    assert orch.pumped == [("R1", "resume")]


@pytest.mark.parametrize("end", ["timeout", "exit", "respawn", "switch", "error"])
def test_watchdog_reclaims_expired_or_invalid_background_wait(env, monkeypatch, end):
    from unittest.mock import Mock
    from anvil.services import background_wait
    from anvil.services.daemon import DaemonManager

    conn, sched, orch, _ = env
    mgr = DaemonManager(sched.db_path)
    monkeypatch.setattr(sched, "_get_daemon", lambda: mgr)
    role = mgr._role("dev")
    role.proc = Mock(pid=1234567)
    role.proc.poll.return_value = None
    conn.execute("UPDATE runs SET suspend_kind='idle' WHERE id='R1'")
    conn.commit()
    now = 0
    monkeypatch.setattr(background_wait, "monotonic", lambda: now)
    wait = role.background_wait
    wait.observe("R1", 0, {"type": "system", "subtype": "task_started",
                           "task_id": "one", "task_type": "local_agent"})
    assert not mgr.waiting_for_background_agents("dev", "R2")
    sched._nudge_stalled(conn)
    assert not orch.pumped
    if end == "exit":
        role.proc.poll.return_value = 1
    elif end == "respawn":
        role.proc_generation += 1
    elif end == "switch":
        wait.bind("R2", 0)
    elif end == "error":
        wait.observe("R1", 0, {"type": "result", "is_error": True})
    else:
        now = background_wait.QUIET_SECONDS
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]


def test_only_identified_progress_extends_wait_and_never_past_cap(monkeypatch):
    from anvil.services import background_wait

    now = 0
    monkeypatch.setattr(background_wait, "monotonic", lambda: now)
    monkeypatch.setattr(background_wait, "QUIET_SECONDS", 10)
    monkeypatch.setattr(config, "DELEGATION_WAIT_SECONDS", 20)
    wait = background_wait.BackgroundWait()
    start = {"type": "system", "subtype": "task_started", "task_type": "local_agent",
             "task_id": "one", "tool_use_id": "tool"}
    wait.observe("R1", 1, start)
    now = 9
    wait.observe(None, 1, {"type": "system", "subtype": "task_progress",
                           "task_id": "one", "usage": {"tool_uses": 1}})
    now = 12
    assert wait.owner(1) == "R1"
    wait.observe("R1", 1, start)
    wait.observe(None, 1, {"type": "system", "subtype": "task_progress",
                           "task_id": "one", "usage": {"tool_uses": 2}})
    now = 20
    assert wait.watchdog_state("R1", 1) == "absolute_timeout"
    assert wait.owner(1) is None
    wait.observe(None, 1, {"type": "system", "subtype": "task_progress",
                           "task_id": "one", "usage": {"tool_uses": 3}})
    assert wait.owner(1) is None


def test_foreground_unrelated_or_failed_tools_cannot_hold_watchdog():
    from anvil.services.background_wait import BackgroundWait

    wait = BackgroundWait()
    wait.observe("R1", 1, {"type": "system", "subtype": "task_started",
                           "task_type": "local_bash", "task_id": "job"})
    wait.observe("R1", 1, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "a", "name": "Task", "input": {}},
        {"type": "text", "text": "run_in_background=true"},
        {"type": "tool_use", "id": "b", "name": "Bash",
         "input": {"run_in_background": True}}]}})
    assert wait.owner(1) is None
    wait.observe("R1", 1, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "c", "name": "Task",
         "input": {"run_in_background": True}}]}})
    assert wait.owner(1) is None  # A requested launch alone is not a live agent.
    wait.observe("R1", 1, {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "c", "is_error": True}]}})
    assert wait.owner(1) is None


def test_background_launch_and_native_start_refer_to_one_agent():
    from anvil.services.background_wait import BackgroundWait

    wait = BackgroundWait()
    wait.observe("R1", 1, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "tool", "name": "Agent",
         "input": {"run_in_background": True}}]}})
    wait.observe("R1", 1, {"type": "system", "subtype": "task_started",
                           "task_type": "local_agent", "task_id": "job"})
    wait.observe("R1", 1, {"type": "user", "tool_use_result": {
        "status": "async_launched", "agentId": "job"}, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tool"}]}})
    assert wait.owner(1) == "R1"
    wait.observe(None, 1, {"type": "system", "subtype": "task_notification",
                           "task_id": "job", "status": "completed"})
    assert wait.owner(1) is None


def test_new_delegation_does_not_hide_expired_sibling(env, monkeypatch):
    conn, sched, orch, wid = env
    monkeypatch.setattr(config, "DELEGATION_WAIT_SECONDS", 60)
    _add_delegation(conn, wid, child_id="C1", age_seconds=120)
    _add_delegation(conn, wid, child_id="C2", age_seconds=1)
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]


@pytest.mark.parametrize("return_run,age,attempts,waiting", [
    ("R1", 1, 0, True), ("R1", 120, 0, False),
    ("R1", 1, 5, False), ("old-run", 1, 0, False),
    (None, 1, 0, False), ("R1", -120, 0, False),
])
def test_dispatch_wait_is_bounded_and_attempt_scoped(
        env, monkeypatch, return_run, age, attempts, waiting):
    conn, sched, orch, wid = env
    monkeypatch.setattr(config, "DISPATCH_RETURN_WAIT_SECONDS", 60)
    monkeypatch.setattr(config, "DISPATCH_RETURN_MAX_ATTEMPTS", 5)
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    conn.execute(
        "INSERT INTO task_dispatches(id,source_task_id,source_workflow_id,"
        "source_step_id,return_run_id,target_task_id,reason_code,reason_json,"
        "status,attempts,created_at,updated_at) VALUES "
        "('D1','T1',?,'S1',?,'T2','test','{}','return_ready',?,?,?)",
        (wid, return_run, attempts, stamp, stamp))
    conn.commit()
    sched._nudge_stalled(conn)
    assert orch.pumped == ([] if waiting else [("R1", "resume")])


def test_progress_replay_does_not_hide_silence_or_drop_late_receipt(monkeypatch):
    from anvil.services import background_wait

    now = 0
    monkeypatch.setattr(background_wait, "monotonic", lambda: now)
    monkeypatch.setattr(background_wait, "QUIET_SECONDS", 10)
    wait = background_wait.BackgroundWait()
    wait.observe("R1", 2, {"type": "system", "subtype": "task_started",
                          "task_id": "child", "task_type": "local_agent"})
    progress = {"type": "system", "subtype": "task_progress", "task_id": "child"}
    now = 8
    wait.observe(None, 2, dict(progress, usage={"total_tokens": 40, "tool_uses": 2}))
    now = 12
    for usage in ({}, {"total_tokens": 40}, {"tool_uses": 1}, {"tool_uses": "invalid"}):
        wait.observe(None, 2, dict(progress, usage=usage))
    assert wait.owner(2) == "R1"
    now = 18
    assert wait.watchdog_state("R1", 2) == "quiet_timeout"
    assert wait.owner(2) is None
    wait.observe(None, 2, dict(progress, usage={"total_tokens": 100}))
    assert wait.owner(2) is None
    receipt = dict(progress, subtype="task_notification", status="completed")
    assert wait.observe(None, 3, receipt) is None
    assert wait.observe(None, 2, receipt) == ("R1", "child")
    assert wait.observe(None, 2, receipt) is None
    assert wait.owner(2) is None


def test_probe_error_does_not_kill_run_or_block_sibling(env, monkeypatch):
    from unittest.mock import Mock
    from anvil import diagnostics

    conn, sched, orch, _ = env
    monkeypatch.setattr(config, "RUN_DEAD_GRACE_SECONDS", 0)
    conn.execute("UPDATE runs SET status='running', native_session_id='rs:dev' WHERE id='R1'")
    conn.execute("INSERT INTO runs (id,role_slug,task_id,status,native_session_id,started_at) "
                 "VALUES ('R2','qa','T1','running','rs:qa',?)", (now_iso(),))
    conn.commit()
    mgr = Mock()

    def status(role):
        if role == "dev":
            raise OSError("unavailable")
        return {"alive": False}

    mgr.status.side_effect = status
    monkeypatch.setattr(sched, "_get_daemon", lambda: mgr)
    record = Mock()
    monkeypatch.setattr(diagnostics, "record", record)
    sched._monitor(conn)
    assert orch.pumped == [("R2", "process_exit")]
    conn.execute("UPDATE runs SET status='failed' WHERE id='R2'")
    sched._monitor(conn)
    assert orch.pumped == [("R2", "process_exit")]
    warnings = [c for c in record.call_args_list if c.args[2] == "probe_unknown"]
    assert len(warnings) == 1 and warnings[0].kwargs["run_id"] == "R1"
    mgr.status.side_effect = None
    mgr.status.return_value = {"alive": False}
    sched._monitor(conn)
    assert orch.pumped[-1] == ("R1", "process_exit")


@pytest.mark.parametrize("binding", ["canonical", "legacy", "replaced", "unbound"])
def test_canonical_restart_and_orphan_cleanup_agree(env, binding):
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET workflow_id=?,step_id='S1',suspend_kind='system_restart' "
                 "WHERE id='R1'", (wid,))
    if binding == "canonical":
        conn.execute("DELETE FROM workflow_steps WHERE workflow_id=?", (wid,))
    elif binding == "legacy":
        conn.execute("DELETE FROM workflow_slices WHERE workflow_id=?", (wid,))
    else:
        conn.execute("UPDATE workflow_slices SET run_id=? WHERE workflow_id=?",
                     ("other" if binding == "replaced" else None, wid))
    conn.commit()
    sched._resume_restarted_runs(conn)
    sched._reap_orphaned_step_runs(conn)
    valid = binding in ("canonical", "legacy")
    assert orch.pumped == ([("R1", "resume")] if valid else [])
    status = conn.execute("SELECT status FROM runs WHERE id='R1'").fetchone()[0]
    assert status == ("suspended" if valid else "failed")


def test_restart_owns_backoff_even_if_idle_watchdog_is_due(env):
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET workflow_id=?,step_id='S1',suspend_kind='system_restart',"
                 "recovery_count=1,ended_at=? WHERE id='R1'", (wid, now_iso()))
    conn.commit()
    sched._resume_restarted_runs(conn)
    sched._nudge_stalled(conn)
    assert not orch.pumped


def test_only_current_output_can_extend_idle_inside_total_budget(env, monkeypatch):
    from types import SimpleNamespace
    conn, sched, orch, wid = env
    conn.execute("UPDATE runs SET suspend_kind='idle' WHERE id='R1'")
    conn.execute("UPDATE workflow_steps SET nudge_count=3 WHERE workflow_id=?", (wid,))
    conn.commit()
    stamp = now_iso()
    manager = SimpleNamespace(enabled=True, status=lambda role: {},
                              turn_output_at=lambda role, rid: stamp)
    monkeypatch.setattr(sched, "_get_daemon", lambda: manager)
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 0)
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]
    assert conn.execute("SELECT nudge_count FROM workflow_steps").fetchone()[0] == 4
    # No new receipt since the last nudge. Don't keep renewing on old work.
    sched._nudge_stalled(conn)
    assert len(orch.pumped) == 1
    assert conn.execute("SELECT status FROM workflow_steps").fetchone()[0] != "running"


@pytest.mark.parametrize("nudges,recoveries,budget,enabled,expected", [
    (3, 0, 6, True, "resume"),
    (5, 0, 6, True, "resume"),
    (6, 0, 6, True, "step_wake_budget_exhausted"),
    (3, 1, 6, True, "step_wake_budget_exhausted"),
    (3, 0, 6, False, "step_stalled"),
    (3, 0, 0, True, "step_stalled"),
])
def test_idle_write_receipt_never_bypasses_total_budget(
        env, monkeypatch, nudges, recoveries, budget, enabled, expected):
    import json
    from unittest.mock import Mock
    from anvil.services.daemon import DaemonManager

    conn, sched, orch, wid = env
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 0)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET", budget)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", enabled)
    conn.execute("UPDATE workflow_steps SET nudge_count=?,recovery_count=? "
                 "WHERE workflow_id=?", (nudges, recoveries, wid))
    conn.execute("UPDATE runs SET status='running',workflow_id=?,step_id='S1' WHERE id='R1'", (wid,))
    conn.commit()
    mgr = DaemonManager(sched.db_path)
    monkeypatch.setattr(sched, "_get_daemon", lambda: mgr)
    monkeypatch.setattr(mgr, "_log", lambda *args: None)
    role = mgr._role("dev")
    role.current_run_id, role.current_task_id = "R1", "T1"
    role.turn_output.begin("R1", role.proc_generation)
    proc = role.proc = Mock(pid=1234567)
    proc.poll.return_value = None
    proc.wait.return_value = 0

    def stream():
        yield json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "w", "name": "Write"}]}}).encode()
        yield json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "w", "is_error": False}]}}).encode()
        yield b'{"type":"result","is_error":false}'
        sched._nudge_stalled(conn)
        role.proc = None

    proc.stdout = stream()
    mgr._reader_loop(role)
    assert orch.pumped == ([("R1", "resume")] if expected == "resume" else [])
    row = conn.execute("SELECT nudge_count,failure_reason FROM workflow_steps").fetchone()
    if expected == "resume":
        assert row["nudge_count"] == nudges + 1
    else:
        assert row["failure_reason"] == expected


def test_turn_receipt_needs_matching_success_and_expires_with_delivery():
    from anvil.services.background_wait import TurnOutput
    output = TurnOutput()
    output.begin("r", 1)

    def tool(name="Edit"):
        output.observe("r", 1, {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": name, "id": "k"}]}}, None)

    def result(key="k", error=False):
        output.observe("r", 1, {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": key, "is_error": error}]}}, None)

    tool("Read")
    result()
    tool()
    result("other")
    result(error=True)
    result()
    assert not output.at("r", 1)
    tool()
    result()
    assert output.at("r", 1)
    assert not output.at("other", 1) and not output.at("r", 2)
    output.observe("r", 1, {"type": "result", "is_error": True}, None)
    assert not output.at("r", 1)
    output.observe(None, 1, {"status": "failed"}, ("r", "agent"))
    assert not output.at("r", 1)
    output.observe(None, 1, {"status": "completed"}, ("r", "agent"))
    assert output.at("r", 1)
    output.begin("r", 1)
    result()
    assert not output.at("r", 1)


@pytest.mark.parametrize("background_flag", [True, False])
def test_idle_parent_keeps_children_across_rss_pressure_and_wake_ticks(
        env, monkeypatch, background_flag):
    """Four children, one slow tail, one recovery and only three wakes left."""
    from unittest.mock import Mock
    from anvil.services import background_wait
    from anvil.services.daemon import DaemonManager

    conn, sched, orch, wid = env
    clock = 0
    monkeypatch.setattr(background_wait, "monotonic", lambda: clock)
    monkeypatch.setattr(config, "STEP_IDLE_NUDGE_SECONDS", 120)
    monkeypatch.setattr(config, "STEP_WAKE_BUDGET_ENFORCE", True)
    mgr = DaemonManager(sched.db_path, idle_release_minutes=15, rss_budget_mib=1536)
    monkeypatch.setattr(sched, "_get_daemon", lambda: mgr)
    role = mgr._role("dev")
    role.proc = Mock(pid=1234567)
    role.proc.poll.return_value = None
    role.current_run_id, role.current_task_id = "R1", "T1"
    gen = role.proc_generation
    monkeypatch.setattr(mgr, "_sample_role_rss", lambda _: int(1940.4 * 1024**2))
    recycle = Mock()
    monkeypatch.setattr(mgr, "_recycle_process_locked", recycle)
    conn.execute("UPDATE runs SET status='running' WHERE id='R1'")
    conn.execute("UPDATE workflow_steps SET recovery_count=1 WHERE workflow_id=?", (wid,))
    conn.commit()

    for key in "abcd":
        launch = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": key, "name": "Agent",
             "input": {"run_in_background": True} if background_flag else {}}]}}
        ack = {"type": "user", "tool_use_result": {
            "status": "async_launched", "agentId": "job-" + key},
            "message": {"content": [{"type": "tool_result", "tool_use_id": key}]}}
        for event in (launch, ack):
            role.background_wait.observe("R1", gen, event)
            mgr._track_subagent(role, event)
    mgr._on_turn_result(role, {"type": "result", "is_error": False}, role.proc)
    recycle.assert_not_called()
    assert role.current_run_id is None
    assert role.background_wait.pending("R1", gen) == set("abcd")
    assert conn.execute("SELECT COUNT(*) FROM run_subagents WHERE run_id='R1' "
                        "AND status='running'").fetchone()[0] == 4

    def finish(key):
        event = {"type": "system", "subtype": "task_notification",
                 "task_id": "job-" + key, "status": "completed"}
        assert role.background_wait.observe(None, gen, event) == ("R1", key)
        mgr._record_background_result("R1", key, event, gen, role.session_id)

    for key in "acd":
        finish(key)
    from anvil.scheduler_phases import advance

    start = datetime.now(timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (start + timedelta(seconds=clock)).astimezone(tz)

    monkeypatch.setattr(advance, "datetime", Clock)
    for clock in range(120, 1201, 120):
        mgr._scan_idle_roles(now=role.last_active + clock)
        sched._nudge_stalled(conn)
    recycle.assert_not_called()
    assert not orch.pumped
    assert tuple(conn.execute("SELECT status,nudge_count,recovery_count FROM workflow_steps "
                              "WHERE workflow_id=?", (wid,)).fetchone()) == ("running", 0, 1)
    assert role.rss_mib > 1536
    finish("b")
    sched._nudge_stalled(conn)
    assert orch.pumped == [("R1", "resume")]
    mgr._scan_idle_roles(now=role.last_active + 1)
    recycle.assert_called_once_with(role, "rss_budget")


def test_async_receipt_needs_a_matching_agent_not_foreground_or_shell():
    from anvil.services.background_wait import BackgroundWait

    wait = BackgroundWait()
    for key, name, status in (("one", "Agent", "completed"), ("two", "Task", ""),
                              ("three", "Bash", "async_launched")):
        wait.observe("run", 1, {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": key, "name": name, "input": {}}]}})
        wait.observe("run", 1, {"type": "user", "tool_use_result": {"status": status},
                                "message": {"content": [
                                    {"type": "tool_result", "tool_use_id": key}]}})
        assert not wait.owner(1)


@pytest.mark.parametrize("boundary", ["turn", "run", "generation", "error", "ambiguous"])
def test_unflagged_async_receipt_cannot_cross_boundaries(boundary):
    from anvil.services.background_wait import BackgroundWait

    wait = BackgroundWait()
    wait.observe("R1", 1, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Task", "id": "a", "input": {}}]}})
    if boundary == "turn":
        wait.observe("R1", 1, {"type": "result"})
    blocks = [{"type": "tool_result", "tool_use_id": "a", "is_error": boundary == "error"}]
    if boundary == "ambiguous":
        blocks.append({"type": "tool_result", "tool_use_id": "b"})
    generation = 2 if boundary == "generation" else 1
    wait.observe("R2" if boundary == "run" else "R1", generation, {
        "type": "user", "tool_use_result": {"status": "async_launched", "agentId": "job"},
        "message": {"content": blocks}})
    assert wait.owner(generation) is None
