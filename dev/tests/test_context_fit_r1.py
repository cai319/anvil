"""#385: R1 strategy change injects a ledger, already-read list and subagent delta."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import context_fit
from anvil.services import workflow as wf_service
from anvil.services import workflow_execution
from anvil.util import jdumps, now_iso


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "r1.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','Implement the new API','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "Investigate call sites", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','dev','T1','running',?)", (now,))
    conn.execute(
        "UPDATE runs SET workflow_id=?, step_id=? WHERE id='R1'",
        (wf["id"], "S1"))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.execute(
        "INSERT INTO context_manifests (run_id, role_slug, task_id, kind, "
        "budget_chars, total_chars, overrun_chars, blocks_json, omitted_json, "
        "created_at) VALUES ('R1','dev','T1','cic',32000,100000,0,?,'[]',?)",
        (jdumps([
            {"source_id": "file:a", "chars": 100},
            {"source_id": "file:a", "chars": 100},
            {"source_id": "file:a", "chars": 100},
        ]), now))
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def _step(conn, wid):
    return conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone()


def _ledger(conn):
    return conn.execute(
        "SELECT * FROM context_remediations ORDER BY id").fetchall()


def _events(conn, action: str):
    return conn.execute(
        "SELECT * FROM events WHERE event_type=? ORDER BY id",
        (f"audit.{action}",)).fetchall()


def test_enforce_r1_writes_ledger_and_delta(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_overflow")

    step = _step(conn, wid)
    assert step["status"] == "pending"
    assert step["run_id"] is None
    note = step["failure_note"] or ""
    assert "## Strategy change (R1)" in note
    assert "目标：" in note
    assert "已完成：" in note
    assert "下一步：" in note
    assert "阻塞：" in note
    assert "文件：" in note
    assert "已读清单" in note
    assert "file:a" in note
    assert "head/tail/grep" in note
    rows = _ledger(conn)
    assert len(rows) == 1
    assert rows[0]["suggested_level"] == "R1"
    assert rows[0]["mode"] == "enforce"
    assert _events(conn, "context.remediation_attempted")


def test_full_protocol_once_when_not_hinted(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    monkeypatch.setattr(
        context_fit, "_supports_subagents", lambda *args, **kwargs: True)

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_overflow")

    step = _step(conn, wid)
    note = step["failure_note"] or ""
    assert "本次启用" in note
    assert "上次已启用" not in note
    assert note.count("## 子代理") == 1
    assert step["subagent_hint"] == 0


def test_delta_only_when_subagents_already_projected(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    monkeypatch.setattr(
        context_fit, "_supports_subagents", lambda *args, **kwargs: True)
    conn.execute(
        "UPDATE workflow_steps SET subagent_hint=1 "
        "WHERE workflow_id=? AND step_id='S1'", (wid,))
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_overflow")

    step = _step(conn, wid)
    note = step["failure_note"] or ""
    assert "上次已启用，本次只改用法" in note
    assert "本次启用" not in note
    # Planning-time hint is authoritative and never rewritten by remediation.
    assert step["subagent_hint"] == 1


def test_r1_preserves_human_supplement(env, monkeypatch):
    conn, wid = env
    monkeypatch.setenv("CONTEXT_FIT_REMEDIATION", "enforce")
    conn.execute(
        "UPDATE runs SET wake_note='human: keep the old endpoint' "
        "WHERE id='R1'")
    conn.commit()

    workflow_execution.fail_step(
        conn, wid, "S1", "context high",
        failure_class="context_overflow")

    note = _step(conn, wid)["failure_note"] or ""
    assert "人工补充（保留）" in note
    assert "human: keep the old endpoint" in note
