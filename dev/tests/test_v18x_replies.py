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
from anvil.services import context_packet
from anvil.services import replies
from anvil.services import roles as roles_service
from anvil.services import session_slots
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
