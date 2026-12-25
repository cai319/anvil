"""v1.8x #225: Mention / Reply Run.

Public seams under test (spec §4.10, Appendix D/E):

- ``replies.create_reply_run`` records ``run_kind=reply`` together with
  ``source_context_address`` / ``target_context_address`` /
  ``handled_in_context_address``, ``target_role_slug``, ``reply_scope`` and
  ``reply_to``;
- a busy target queues the reply run, an unauthorized target rejects it, and
  neither falls back to another Slice or Role;
- a completed Slice stays done and no new work Attempt is created;
- a temporary reply is only allowed when the contract explicitly permits it and
  never overwrites the target work slot.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_assembler
from anvil.services import context_packet, context_window_policy, daemon_common
from anvil.services import mention_wake
from anvil.services import replies
from anvil.services import roles as roles_service
from anvil.services import session_slots
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "data" / "agents")
    conn = connect(str(tmp_path / "replies.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,assignee,created_at,updated_at) "
        "VALUES ('T1','reply','todo','dev',?,?)", (now, now))
    for slug in ("dev", "qa"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "slice", "role": "dev",
                   "acceptance": ["ok"]}],
    })
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def _addr(**overrides) -> dict:
    base = {"task_id": "T1", "workflow_id": "W1", "slice_id": "S1",
            "stage": "work"}
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def _run(conn, **overrides) -> dict:
    values = {
        "task_id": "T1",
        "target_role": "dev",
        "source_address": _addr(),
        "target_address": _addr(),
        "reply_scope": "slice",
        "message": "REPLYUNIQUE 请补充复现步骤",
        "reply_to": "M-1",
    }
    values.update(overrides)
    return replies.create_reply_run(conn, **values)


def test_reply_run_records_explicit_addresses_and_scope(env):
    conn, wid = env
    session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wid, slice_id="S1",
        stage="work", session_id="sess-target", runtime_id="rt",
        cwd="/tmp/ws", model_id="m")
    source = _addr(workflow_id=wid, slice_id="S1")
    target = _addr(workflow_id=wid, slice_id="S1")

    result = _run(conn, source_address=source, target_address=target)
    run = result["run"]

    assert run["run_kind"] == "reply"
    assert run["target_role_slug"] == "dev"
    assert run["reply_scope"] == "slice"
    assert run["reply_to"] == "M-1"
    assert json.loads(run["source_context_address"]) == source
    assert json.loads(run["target_context_address"]) == target
    assert json.loads(run["handled_in_context_address"]) == target
    # A reply run is not a work Attempt and does not own the Slice step.
    assert run["step_id"] is None


def test_unauthorized_target_rejects_without_redirect(env):
    conn, wid = env
    with pytest.raises(replies.UnauthorizedReply):
        _run(conn, target_role="qa", source_address=_addr(workflow_id=wid),
             target_address=_addr(workflow_id=wid))

    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1'").fetchone()["n"] == 0


def test_busy_target_queues_without_taking_another_session(env):
    conn, wid = env
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "stage, started_at) VALUES ('WORK-RUN','dev','T1','running',?,?, 'work',?)",
        (wid, "S1", now_iso()))
    conn.commit()

    result = _run(conn, source_address=_addr(workflow_id=wid),
                  target_address=_addr(workflow_id=wid), allow_temporary=True)

    assert result["queued"] is True
    assert result["run"]["run_kind"] == "reply"
    assert result["run"]["status"] == "created"
    # Busy target is queued, not resumed: no reply session is bound.
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM context_slots WHERE reply_run_id=?",
        (result["run"]["id"],)).fetchone()["n"] == 0
    # The existing work run is untouched.
    work = conn.execute("SELECT * FROM runs WHERE id='WORK-RUN'").fetchone()
    assert work["status"] == "running"


def test_completed_slice_stays_done_and_no_new_attempt(env):
    conn, wid = env
    conn.execute(
        "UPDATE workflow_steps SET status='done', run_id='OLD-WORK', "
        "updated_at=? WHERE workflow_id=? AND step_id='S1'", (now_iso(), wid))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "stage, started_at) VALUES ('OLD-WORK','dev','T1','completed',?,?, 'work',?)",
        (wid, "S1", now_iso()))
    conn.commit()

    result = _run(conn, source_address=_addr(workflow_id=wid),
                  target_address=_addr(workflow_id=wid), allow_temporary=True)

    step = conn.execute(
        "SELECT status, run_id FROM workflow_steps "
        "WHERE workflow_id=? AND step_id='S1'", (wid,)).fetchone()
    assert step["status"] == "done"
    assert step["run_id"] == "OLD-WORK"
    # No work Attempt was created; the reply run is the only new row.
    work_runs = conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1' "
        "AND COALESCE(run_kind,'work')='work'").fetchone()["n"]
    assert work_runs == 1
    assert result["run"]["run_kind"] == "reply"
    assert result["run"]["step_id"] is None


def test_resumable_reply_reuses_target_session_without_overwriting_work_slot(env):
    conn, wid = env
    work_slot = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wid, slice_id="S1",
        stage="work", session_id="sess-work", runtime_id="rt", cwd="/tmp/ws",
        model_id="m")

    result = _run(conn, source_address=_addr(workflow_id=wid),
                  target_address=_addr(workflow_id=wid), allow_temporary=False)

    assert result["queued"] is False
    assert result["temporary"] is False
    work = conn.execute(
        "SELECT * FROM context_slots WHERE slot_id=?", (work_slot,)).fetchone()
    assert work["scope"] == "slice"
    assert work["session_id"] == "sess-work"
    reply = conn.execute(
        "SELECT * FROM context_slots WHERE reply_run_id=?",
        (result["run"]["id"],)).fetchone()
    assert reply["scope"] == "reply"
    assert reply["session_id"] == "sess-work"
    assert reply["slot_id"] != work_slot


def test_temporary_reply_requires_contract_and_never_overwrites_work_slot(env):
    conn, wid = env
    # An expired/reaped work binding is present but not resumable.
    work_slot = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wid, slice_id="S1",
        stage="work", session_id="sess-old", status="reaped")
    conn.commit()

    with pytest.raises(replies.ReplyBlocked):
        _run(conn, source_address=_addr(workflow_id=wid),
             target_address=_addr(workflow_id=wid), allow_temporary=False)
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1'").fetchone()["n"] == 0

    result = _run(conn, source_address=_addr(workflow_id=wid),
                  target_address=_addr(workflow_id=wid), allow_temporary=True)
    assert result["temporary"] is True
    handled = result["handled_in_context_address"]
    assert handled["stage"] == "reply"
    assert handled["reply_run_id"] == result["run"]["id"]
    reply = conn.execute(
        "SELECT * FROM context_slots WHERE reply_run_id=?",
        (result["run"]["id"],)).fetchone()
    assert reply["scope"] == "reply"
    assert reply["session_id"] == ""
    work = conn.execute(
        "SELECT * FROM context_slots WHERE slot_id=?", (work_slot,)).fetchone()
    assert work["status"] == "reaped"
    assert work["session_id"] == "sess-old"


def test_task_scoped_reply_carries_no_slice_or_cycle_coordinates(env):
    conn, wid = env
    result = _run(
        conn, reply_scope="task",
        source_address={"task_id": "T1", "stage": "work"},
        target_address={"task_id": "T1"}, allow_temporary=True)

    run = result["run"]
    target = json.loads(run["target_context_address"])
    assert run["reply_scope"] == "task"
    assert set(target) == {"task_id", "stage"}
    assert target["task_id"] == "T1"
    assert "slice_id" not in target and "cycle_id" not in target


def test_cycle_scoped_reply_records_cycle_coordinates(env):
    conn, wid = env
    now = now_iso()
    conn.execute(
        "INSERT INTO cycles (cycle_id, workflow_id, loop_item_id, cycle_key, "
        "title, state, split_plan_id, created_at) "
        "VALUES ('C1',?,'L1','C1','cycle','published','P1',?)", (wid, now))
    conn.commit()

    result = _run(
        conn, reply_scope="cycle",
        source_address=_addr(workflow_id=wid, slice_id="S1"),
        target_address={"task_id": "T1", "workflow_id": wid,
                        "loop_item_id": "L1", "cycle_id": "C1"},
        allow_temporary=True)

    run = result["run"]
    target = json.loads(run["target_context_address"])
    assert run["reply_scope"] == "cycle"
    assert target["cycle_id"] == "C1"
    assert target["loop_item_id"] == "L1"
    assert target["workflow_id"] == wid
    assert "slice_id" not in target


def test_reply_run_is_delivered_as_reply_context_packet(env):
    conn, wid = env
    result = _run(
        conn, source_address=_addr(workflow_id=wid),
        target_address=_addr(workflow_id=wid), allow_temporary=True,
        candidate_version_id="git:abc123")

    packet = context_packet.build_context_packet(
        conn, run_id=result["run"]["id"], role_slug="dev", stage="reply")

    assert packet.address.address_type == context_packet.ADDRESS_REPLY_RUN
    names = {block["name"] for block in packet.blocks}
    assert {"reply_addresses", "message", "reply_scope",
            "authorized_candidate"} <= names
    assert "REPLYUNIQUE" in packet.render()
    assert packet.address.attempt_id is None


def test_pending_decision_blocks_its_slice_and_successors_only(env):
    """S1 的 pending 决策阻塞 S1/S2，但不能阻塞无依赖的 S3。"""
    conn, wid = env
    now = now_iso()
    for sid, deps in (("S2", ["S1"]), ("S3", [])):
        conn.execute(
            "INSERT INTO workflow_slices "
            "(id, workflow_id, slice_id, step_id, slice_kind, title, role_slug, "
            "depends_on_json, created_at, updated_at) "
            "VALUES (?,?,?,?, 'plain', ?, 'dev', ?, ?, ?)",
            (f"{wid}:{sid}", wid, sid, sid, sid, json.dumps(deps), now, now))
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES ('D-SCOPE','T1',?,1,'S1','[]','pending',?)", (wid, now))
    conn.commit()

    assert replies._blocking_pending_decision(
        conn, task_id="T1", workflow_id=wid, target_slice="S1") is not None
    assert replies._blocking_pending_decision(
        conn, task_id="T1", workflow_id=wid, target_slice="S2") is not None
    assert replies._blocking_pending_decision(
        conn, task_id="T1", workflow_id=wid, target_slice="S3") is None


def test_terminate_cancels_pending_decisions(env):
    conn, wid = env
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES ('D-STALE','T1',?,1,'S1','[]','pending',?)", (wid, now_iso()))
    conn.commit()
    wf_service.terminate_running_workflows(conn, "T1", "test_terminate")
    row = conn.execute(
        "SELECT state FROM decision_requests WHERE id='D-STALE'").fetchone()
    assert row["state"] == "cancelled"


def test_reply_is_blocked_while_human_decision_pending(env):
    """Cindy 不能在 human 拍板前先答复角色，否则决策会变成无效遗留。"""
    conn, wid = env
    session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wid, slice_id="S1",
        stage="work", session_id="sess-target", runtime_id="rt",
        cwd="/tmp/ws", model_id="m")
    now = now_iso()
    conn.execute(
        "INSERT INTO decision_requests (id, task_id, workflow_id, execution_no, "
        "slice_id, questions_json, state, created_at) "
        "VALUES ('D-PENDING','T1',?,1,'S1','[]','pending',?)", (wid, now))
    conn.commit()
    with pytest.raises(replies.ReplyBlocked):
        _run(conn, source_address=_addr(workflow_id=wid),
             target_address=_addr(workflow_id=wid))


# ---- #375: reply runs use the Task-level reply slot, never a Cycle slot -----


class _FakeOrchestrator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, action, payload):
        self.calls.append((run_id, action))


def _task_row(conn) -> dict:
    return dict(conn.execute("SELECT * FROM tasks WHERE id='T1'").fetchone())


def _workflow_row(conn, wid: str) -> dict:
    return dict(conn.execute(
        "SELECT * FROM workflows WHERE id=?", (wid,)).fetchone())


def _reply_slot_audit(conn) -> dict | None:
    row = conn.execute(
        "SELECT payload_json FROM audit "
        "WHERE action='context.reply_slot_resolved' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return json.loads(row["payload_json"]) if row else None


def test_reply_run_uses_task_reply_slot_and_ignores_cycle_key(env):
    """#375: a Slice reply whose Cycle differs from the step id still runs in
    the Task-level ``(task_id, stage='reply')`` slot and leaves the work slot
    untouched."""
    conn, wid = env
    # Same physical Slice (step id S1) belongs to Cycle CYC-A: the identity
    # used by reply routing must not be the step id.
    conn.execute(
        "UPDATE workflow_steps SET cycle_key='CYC-A' "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()
    work_slot = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wid, slice_id="S1",
        stage="work", session_id="sess-work", runtime_id="rt", cwd="/tmp/ws",
        model_id="m")
    conn.commit()

    target = {"task_id": "T1", "workflow_id": wid, "slice_id": "S1",
              "cycle_id": "CYC-A", "stage": "work"}
    result = replies.create_reply_run(
        conn, task_id="T1", target_role="dev", reply_scope="slice",
        source_address=_addr(workflow_id=wid, slice_id="SRC"),
        target_address=target, message="REPLYUNIQUE 请补充复现步骤",
        reply_to="M-1", allow_temporary=True)
    run = result["run"]

    assert run["run_kind"] == "reply"
    assert run["step_id"] is None
    assert run["cycle_key"] is None
    assert run["stage"] == context_window_policy.REPLY_STAGE
    resolved = daemon_common.context_key(
        run["task_id"], run.get("cycle_key"), stage=run.get("stage"),
        slice_id=str(run.get("step_id") or "").strip() or None)
    assert resolved == context_window_policy.reply_slot("T1") == "T1::stage::reply"
    # The Cycle coordinate stays in the recorded reply address for audit.
    assert json.loads(run["target_context_address"])["cycle_id"] == "CYC-A"

    work = conn.execute(
        "SELECT * FROM context_slots WHERE slot_id=?", (work_slot,)).fetchone()
    assert work["scope"] == "slice"
    assert work["session_id"] == "sess-work"
    assert work["status"] == "idle"

    audit = _reply_slot_audit(conn)
    assert audit is not None
    assert audit["run_id"] == run["id"]
    assert audit["context_key"] == "T1::stage::reply"
    assert audit["ignored_cycle_key"] == "CYC-A"


def test_mention_reuses_suspended_slice_work_run(env):
    """#375: an active/suspended Slice work Run is resumed, not replaced."""
    conn, wid = env
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET cycle_key='CYC-A', status='running', "
        "run_id='R-WORK' WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id, "
        "cycle_key, stage, started_at) VALUES "
        "('R-WORK','dev','T1','suspended',?,'S1','CYC-A','work',?)",
        (wid, now))
    conn.commit()

    orch = _FakeOrchestrator()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn), "dev", "补充说明", "human",
        _workflow_row(conn, wid), source_slice_key="CYC-A",
        source_step_id="S1") is True

    assert orch.calls == [("R-WORK", "resume")]
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T1'").fetchone()["n"] == 1


def test_mention_without_active_run_uses_task_reply_slot(env):
    """#375: with no work Run, the reply Run lands in the Task reply slot and
    never binds the Slice work slot."""
    conn, wid = env
    conn.execute(
        "UPDATE workflow_steps SET cycle_key='CYC-A', status='pending', "
        "run_id=NULL WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()
    work_slot = session_slots.bind(
        conn, role_slug="dev", task_id="T1", workflow_id=wid, slice_id="S1",
        stage="work", session_id="sess-work", runtime_id="rt", cwd="/tmp/ws",
        model_id="m")
    conn.commit()

    orch = _FakeOrchestrator()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn), "dev", "补充说明", "human",
        _workflow_row(conn, wid), source_slice_key="CYC-A",
        source_step_id="S1") is True

    assert len(orch.calls) == 1 and orch.calls[0][1] == "wake"
    run = conn.execute(
        "SELECT * FROM runs WHERE task_id='T1' ORDER BY started_at DESC "
        "LIMIT 1").fetchone()
    run = dict(run)
    assert run["stage"] == context_window_policy.REPLY_STAGE
    assert run["cycle_key"] is None
    assert run["step_id"] is None
    assert daemon_common.context_key(
        run["task_id"], run.get("cycle_key"), stage=run.get("stage")) == (
            context_window_policy.reply_slot("T1"))

    work = conn.execute(
        "SELECT * FROM context_slots WHERE slot_id=?", (work_slot,)).fetchone()
    assert work["scope"] == "slice"
    assert work["session_id"] == "sess-work"
    assert work["status"] == "idle"

    audit = _reply_slot_audit(conn)
    assert audit is not None
    assert audit["run_id"] == run["id"]
    assert audit["context_key"] == "T1::stage::reply"


def test_task_reply_slot_packet_keeps_trigger_message_once(env):
    """#375 keeps #373: the mention trigger appears once in the reply packet."""
    conn, wid = env
    conn.execute(
        "UPDATE workflow_steps SET cycle_key='CYC-A', status='pending', "
        "run_id=NULL WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()
    message = "TRIGGERUNIQUE 请补充复现步骤"
    tasks_service.comment(conn, "T1", "human", message)
    conn.commit()

    orch = _FakeOrchestrator()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn), "dev", message, "human",
        _workflow_row(conn, wid), source_slice_key="CYC-A",
        source_step_id="S1") is True
    run = conn.execute(
        "SELECT * FROM runs WHERE task_id='T1' ORDER BY started_at DESC "
        "LIMIT 1").fetchone()
    run = dict(run)

    text = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id="T1", stage="reply",
        warm=False, dedupe_projection=True).render()
    assert text.count(message) == 1


def _ordinary_mention(conn, wid):
    orch = _FakeOrchestrator()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn), "dev", "确认文档排版", "qa",
        _workflow_row(conn, wid), source_step_id="S1", request_id="REQ-1")
    return orch.calls[0][0]


def test_plain_mention_survives_real_preflight_and_packet(env):
    from anvil.services import context_preflight
    conn, wid = env
    rid = _ordinary_mention(conn, wid)
    report = context_preflight.preflight_run(conn, rid)
    assert report["ok"], report["missing_blocks"]
    packet = context_packet.build_context_packet(conn, run_id=rid)
    assert packet.render().count("确认文档排版") == 1
    assert "未授权候选版本" in packet.render()
    assert "request_id=REQ-1" in packet.render()
    assert packet.candidate_version is None
    assert packet.address.attempt_id is None


@pytest.mark.parametrize("failure", ["context_input_missing", "network_outage"])
def test_reply_recovery_preserves_envelope_or_stops(env, monkeypatch, failure):
    from anvil.services import context_preflight
    from anvil.scheduler import Scheduler
    conn, wid = env
    rid = _ordinary_mention(conn, wid)
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
    conn.execute("UPDATE runs SET status='failed',failure_class=?,ended_at=? WHERE id=?",
                 (failure, now_iso(), rid))
    conn.commit()
    sched = Scheduler("db", orchestrator=None)
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    monkeypatch.setattr(sched, "_run_recovery_backoff", lambda _: 0)
    for _ in range(3):
        sched._recover_failed_runs(conn)
    rows = conn.execute("SELECT * FROM runs WHERE task_id='T1' ORDER BY rowid").fetchall()
    if failure == "context_input_missing":
        assert len(rows) == 1 and rows[0]["recovery_exhausted"]
        return
    assert len(rows) == 2 and rows[1]["recovery_of_run_id"] == rid
    report = context_preflight.preflight_run(conn, rows[1]["id"])
    assert report["ok"], report["missing_blocks"]
    assert "确认文档排版" in context_packet.build_context_packet(conn, run_id=rows[1]["id"]).render()


def test_recovery_keeps_explicit_candidate_and_rebinds_temporary_address(env, monkeypatch):
    from anvil.scheduler import Scheduler
    conn, wid = env
    old = _run(conn, source_address=_addr(workflow_id=wid),
               target_address=_addr(workflow_id=wid), allow_temporary=True,
               candidate_version_id="git:abc123", completion_policy="turn")["run"]
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
    conn.execute("UPDATE runs SET status='failed',failure_class='network_outage',"
                 "ended_at=?,wake_note='第二条请求' WHERE id=?", (now_iso(), old["id"]))
    conn.commit()
    sched = Scheduler("db", orchestrator=None)
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    monkeypatch.setattr(sched, "_run_recovery_backoff", lambda _: 0)
    sched._recover_failed_runs(conn)
    new = conn.execute("SELECT * FROM runs WHERE recovery_of_run_id=?", (old["id"],)).fetchone()
    assert new["completion_policy"] == "turn"
    assert new["run_kind"] == "reply" and new["reply_to"] == "M-1"
    assert "第二条请求" in new["wake_note"]
    assert json.loads(new["handled_in_context_address"])["reply_run_id"] == new["id"]
    packet = context_packet.build_context_packet(conn, run_id=new["id"])
    assert packet.candidate_version == "git:abc123"
    assert packet.address.attempt_id is None


def test_old_incomplete_reply_is_not_cloned_or_filled_from_unrelated_text(env, monkeypatch):
    from anvil.scheduler import Scheduler
    conn, wid = env
    rid = _ordinary_mention(conn, wid)
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
    conn.execute("UPDATE runs SET status='failed',failure_class='delivery_error',"
                 "ended_at=?, message=NULL, reply_scope=NULL WHERE id=?", (now_iso(), rid))
    conn.commit()
    sched = Scheduler("db", orchestrator=None)
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    monkeypatch.setattr(sched, "_run_recovery_backoff", lambda _: 0)
    for _ in range(3):
        sched._recover_failed_runs(conn)
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    events = conn.execute("SELECT payload_json FROM events WHERE event_type='run.recovery_exhausted'").fetchall()
    assert len(events) == 1
    assert json.loads(events[0][0])["reason"] == "reply_inputs_unavailable"
    assert not conn.execute("SELECT 1 FROM events WHERE event_type='run.auto_recovery'").fetchone()


def test_reply_retry_respects_freeze_and_keeps_retry_budget(env, monkeypatch):
    from anvil.scheduler import Scheduler
    from anvil.services import governance
    conn, wid = env
    rid = _ordinary_mention(conn, wid)
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
    conn.execute("UPDATE runs SET status='failed',failure_class='network_outage',ended_at=? "
                 "WHERE id=?", (now_iso(), rid))
    conn.commit()
    sched = Scheduler("db", orchestrator=None)
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    monkeypatch.setattr(sched, "_run_recovery_backoff", lambda _: 0)
    governance.set_freeze(conn, True)
    sched._recover_failed_runs(conn)
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    governance.set_freeze(conn, False)
    sched._recover_failed_runs(conn)
    assert conn.execute("SELECT recovery_count FROM runs WHERE recovery_of_run_id=?", (rid,)).fetchone()[0] == 1


def test_reply_retry_defers_on_preflight_error_then_rechecks_role(env, monkeypatch):
    from anvil.scheduler import Scheduler
    from anvil.services import context_preflight
    conn, wid = env
    rid = _ordinary_mention(conn, wid)
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
    conn.execute("UPDATE runs SET status='failed',failure_class='network_outage',ended_at=? "
                 "WHERE id=?", (now_iso(), rid))
    conn.commit()
    sched = Scheduler("db", orchestrator=None)
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    monkeypatch.setattr(sched, "_run_recovery_backoff", lambda _: 0)
    with monkeypatch.context() as patch:
        patch.setattr(context_preflight, "preflight_run",
                      lambda *_: {"ok": False, "status": context_preflight.STATUS_ERROR})
        sched._recover_failed_runs(conn)
    assert not conn.execute("SELECT recovery_exhausted FROM runs WHERE id=?", (rid,)).fetchone()[0]
    conn.execute("UPDATE roles SET enabled=0 WHERE slug='dev'")
    conn.commit()
    sched._recover_failed_runs(conn)
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert conn.execute("SELECT recovery_exhausted FROM runs WHERE id=?", (rid,)).fetchone()[0]


def test_full_page_waiting_for_humans_cannot_starve_reply_recovery(env, monkeypatch):
    from anvil.scheduler import Scheduler
    from anvil.services import runs
    conn, wid = env
    rid = _ordinary_mention(conn, wid)
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id='T1'")
    # An older page of unrelated failures remains on hold across scans.
    for _ in range(20):
        run = runs.create_run(conn, "qa", "T1")
        conn.execute("UPDATE runs SET status='failed',failure_class='network_outage',ended_at=? "
                     "WHERE id=?", (now_iso(), run["id"]))
    conn.execute("UPDATE runs SET status='failed',failure_class='network_outage',ended_at=? "
                 "WHERE id=?", (now_iso(), rid))
    conn.commit()
    sched = Scheduler("db", orchestrator=None)
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    monkeypatch.setattr(sched, "_run_recovery_backoff", lambda _: 0)
    monkeypatch.setattr(sched, "_waiting_for_human", lambda db, task, role, *a, **kw: role == "qa")
    for _ in range(3):
        sched._recover_failed_runs(conn)
    assert conn.execute("SELECT COUNT(*) FROM runs WHERE recovery_of_run_id=?", (rid,)).fetchone()[0] == 1


def _legacy_reply(conn, wid, status):
    """Pre-upgrade reply row. The original message cannot be inferred."""
    from anvil.services import runs

    old = runs.create_run(conn, "dev", "T1", stage="reply", origin="mention",
                          workflow_id=wid, prompt="历史提示")
    if status != "created":
        assert runs.set_status(conn, old["id"], status, suspend_kind=runs.SUSPEND_IDLE,
                               from_statuses=("created",))
    conn.commit()
    return old["id"]


def _render_delivery(conn, rid, *, cold=True):
    from anvil.services import context_delivery

    row = conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
    request = context_delivery.ContextDeliveryRequest(
        role=row["role_slug"], run_id=rid, task_id=row["task_id"],
        workflow_id=row["workflow_id"], stage=row["stage"], cic_pending=cold,
        wake_note=row["wake_note"], body=row["prompt"] or "")
    return context_delivery.ContextDelivery().build(conn, request).rendered_text


def test_incomplete_idle_reply_is_not_a_target_for_new_mentions(env):
    conn, wid = env
    old = _legacy_reply(conn, wid, "suspended")
    rid = _ordinary_mention(conn, wid)
    assert rid != old
    text = _render_delivery(conn, rid)
    assert text.count("确认文档排版") == 1 and "历史提示" not in text
    row = conn.execute("SELECT * FROM runs WHERE id=?", (old,)).fetchone()
    assert row["status"] == "suspended" and row["prompt"] == "历史提示"
    assert row["message"] is None and row["wake_note"] is None


@pytest.mark.parametrize("cold", [False, True])
def test_resume_complete_reply_carries_new_turn_only_once(env, cold):
    from anvil.services import runs

    conn, wid = env
    rid = _ordinary_mention(conn, wid)
    assert runs.set_status(conn, rid, "suspended", suspend_kind=runs.SUSPEND_IDLE,
                           from_statuses=("created",))
    orch = _FakeOrchestrator()
    for _ in range(2):
        assert mention_wake.wake_mentioned_role(
            conn, orch, "db", _task_row(conn), "dev", "请检查第二版", "qa",
            _workflow_row(conn, wid), request_id="REQ-2")
    assert orch.calls == [(rid, "resume")] * 2
    text = _render_delivery(conn, rid, cold=cold)
    assert text.count("请检查第二版") == 1 and "REQ-2" in text
    assert runs.get_run(conn, rid)["message"] == "确认文档排版"


@pytest.mark.parametrize("status", ["created", "projecting"])
def test_incomplete_queued_reply_leaves_new_mention_in_outbox(env, status, monkeypatch):
    from anvil.services import mentions, runs

    conn, wid = env
    monkeypatch.setattr(config, "DISPATCH_TRANSIENT_BACKOFF_SECONDS", (0.0,))
    old = _legacy_reply(conn, wid, status)
    sent = mentions.send(conn, task_id="T1", sender="qa", body="新校对请求", mentions=["dev"])
    orch = _FakeOrchestrator()
    first = mentions.process_due(conn, orchestrator=orch, db_path="db")
    assert first["deferred"] == 1 and not orch.calls
    delivery = conn.execute("SELECT * FROM mention_deliveries WHERE activity_id=?",
                            (sent["activity_id"],)).fetchone()
    assert delivery["attempts"] == 0 and delivery["next_attempt_at"]
    assert not runs.get_run(conn, old)["wake_note"]
    assert runs.set_status(conn, old, "failed", ended_at=now_iso(),
                           failure_class="context_input_missing", from_statuses=(status,))
    second = mentions.process_due(conn, orchestrator=orch, db_path="db",
                                  now=delivery["next_attempt_at"])
    assert second["woken"] == 1
    assert len(orch.calls) == 1 and orch.calls[0][0] != old
    assert "新校对请求" in _render_delivery(conn, orch.calls[0][0])


def test_legacy_idle_with_delivery_in_flight_defers_without_double_wake(env):
    from anvil.services import run_delivery

    conn, wid = env
    rid = _legacy_reply(conn, wid, "suspended")
    assert run_delivery.enqueue(conn, rid)
    orch = _FakeOrchestrator()
    outcome = {}
    assert not mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn), "dev", "新请求", "qa",
        _workflow_row(conn, wid), outcome=outcome)
    assert outcome["status"] == "deferred" and not orch.calls
    assert run_delivery.is_queued(conn, rid)
    assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
