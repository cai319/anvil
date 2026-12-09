"""Workflow / step 状态单写者边界（#184）。

只断言状态服务自身的可观察行为：status-scoped CAS、终态来源必须显式放行、
workflow 与 step 的迁移约束、以及非状态生命周期字段写不改变状态。
"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import workflow_state
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "state.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','状态单写者','todo',?,?)", (now, now))
    c.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES ('W1','T1','{}','running',?,?)", (now, now))
    for step_id in ("S1", "S2"):
        c.execute(
            "INSERT INTO workflow_steps (workflow_id,step_id,title,role_slug,status,"
            "updated_at) VALUES ('W1',?,?,'dev','pending',?)",
            (step_id, step_id, now))
    c.commit()
    yield c
    c.close()


def _step(conn, step_id="S1") -> dict:
    return dict(conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id='W1' AND step_id=?",
        (step_id,)).fetchone())


def _workflow(conn) -> dict:
    return dict(conn.execute(
        "SELECT * FROM workflows WHERE id='W1'").fetchone())


def test_step_transition_requires_matching_source_status(conn):
    assert workflow_state.transition_step(
        conn, "W1", "S1", "running", from_statuses=("pending",)) is True
    # CAS：来源状态已变化，旧来源的并发写不能覆盖新状态。
    assert workflow_state.transition_step(
        conn, "W1", "S1", "failed", from_statuses=("pending",)) is False
    assert _step(conn)["status"] == "running"


def test_step_transition_rejects_unknown_status(conn):
    with pytest.raises(ValueError):
        workflow_state.transition_step(
            conn, "W1", "S1", "bogus", from_statuses=("pending",))
    assert _step(conn)["status"] == "pending"


def test_terminal_step_source_needs_explicit_opt_in(conn):
    workflow_state.transition_step(
        conn, "W1", "S1", "approved", from_statuses=("pending",))
    # 普通迁移不得把 approved 回退；返工/修订必须显式声明允许终态来源。
    with pytest.raises(ValueError):
        workflow_state.transition_step(
            conn, "W1", "S1", "pending", from_statuses=("approved",))
    assert workflow_state.transition_step(
        conn, "W1", "S1", "pending", from_statuses=("approved",),
        allow_terminal_source=True) is True
    assert _step(conn)["status"] == "pending"


def test_status_exclude_also_guards_terminal_sources(conn):
    workflow_state.transition_step(
        conn, "W1", "S1", "skipped", from_statuses=("pending",))
    with pytest.raises(ValueError):
        # 只排除 running 会允许 skipped -> pending，必须显式放行终态。
        workflow_state.transition_step(
            conn, "W1", "S1", "pending", status_exclude=("running",))
    assert _step(conn)["status"] == "skipped"


def test_bulk_step_transition_only_touches_matching_rows(conn):
    now = now_iso()
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id='W1' "
        "AND step_id='S2'")
    conn.commit()
    count = workflow_state.transition_steps(
        conn, "W1", "failed", from_statuses=("pending",), fields={"ended_at": now})
    assert count == 1
    assert _step(conn, "S1")["status"] == "failed"
    assert _step(conn, "S1")["ended_at"] == now
    assert _step(conn, "S2")["status"] == "running"


def test_workflow_transition_cas_and_terminal_reopen(conn):
    assert workflow_state.transition_workflow(
        conn, "W1", "done", from_statuses=("running",),
        fields={"finished_at": now_iso()}) is True
    assert workflow_state.transition_workflow(
        conn, "W1", "terminated", from_statuses=("running",)) is False
    with pytest.raises(ValueError):
        workflow_state.transition_workflow(
            conn, "W1", "running", from_statuses=("done",))
    assert workflow_state.reopen_workflow(conn, "W1") is True
    assert _workflow(conn)["status"] == "running"
    assert _workflow(conn)["finished_at"] is None


def test_metadata_helpers_do_not_change_status(conn):
    workflow_state.record_step_packet(
        conn, "W1", "S1", packet_id="PK1", submitted_at="2026-01-01T00:00:00+00:00")
    step = _step(conn)
    assert step["packet_id"] == "PK1"
    assert step["submitted_at"] == "2026-01-01T00:00:00+00:00"
    assert step["status"] == "pending"

    workflow_state.record_step_nudge(conn, "W1", "S1", now="2026-01-01T00:00:01+00:00")
    step = _step(conn)
    assert step["nudge_count"] == 1
    assert step["last_nudge_at"] == "2026-01-01T00:00:01+00:00"
    assert step["status"] == "pending"
