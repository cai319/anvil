"""#386: window and tool-catalog corrections apply to the next retry only."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import context_fit
from anvil.services import context_budget
from anvil.services import context_fit_remediation
from anvil.services import context_fit_policy
from anvil.services import workflow as wf_service
from anvil.util import jdumps, now_iso


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "config.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
        "VALUES ('R1','dev','T1','running',?)", (now,))
    conn.execute(
        "UPDATE runs SET workflow_id=?, step_id=? WHERE id='R1'",
        (wf["id"], "S1"))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', "
        "started_at=? WHERE workflow_id=? AND step_id='S1'", (now, wf["id"]))
    conn.commit()
    yield conn, wf["id"]
    conn.close()


def _step_dict(conn, wid):
    return dict(conn.execute(
        "SELECT * FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (wid,)).fetchone())


def _seed_evidence(conn, wid, cause, evidence):
    conn.execute(
        "INSERT INTO context_remediations "
        "(run_id, task_id, workflow_id, step_id, role_slug, trigger, cause, "
        " confidence, suggested_level, attempt, mode, evidence_json, "
        " decision_json, created_at) "
        "VALUES ('R1','T1',?, 'S1','dev','context_overflow',?,0.95,'R0',1,"
        "'enforce',?,'{}',?)",
        (wid, cause, jdumps(evidence), now_iso()))


def _decision(cause):
    return context_fit_policy.ContextFitDecision(
        level=context_fit_policy.CONTEXT_FIT_R0,
        cause=cause,
        confidence=0.95,
        reason="config mismatch",
        parameters={
            "mode": context_fit_policy.CONTEXT_FIT_MODE_ENFORCE,
            "global_cap": 400_000,
            "backoff_base_seconds": 1,
            "backoff_max_seconds": 2,
        },
    )


def test_window_override_is_corrected_up_and_capped():
    assert context_fit_policy.fit_window_override(
        300_000, 200_000, global_cap=400_000) == 300_000
    assert context_fit_policy.fit_window_override(
        500_000, 200_000, global_cap=400_000) == 400_000
    assert context_fit_policy.fit_window_override(
        0, 200_000, global_cap=400_000) == 200_000
    assert context_fit_policy.fit_window_override(
        0, 0, global_cap=400_000) == 400_000


def test_tool_catalog_reduction_is_bounded_and_deduped():
    assert context_fit_policy.reduce_tool_catalog(
        ["a", "b", "a", "c"], 2) == ("a", "b")
    assert context_fit_policy.reduce_tool_catalog([], 3) == ()
    assert context_fit_policy.reduce_tool_catalog(
        [f"t{i}" for i in range(25)], 20) == tuple(
            f"t{i}" for i in range(20))


def test_step_override_roundtrip_merges(env):
    conn, _ = env
    context_budget.set_step_override(
        conn, "W1", "S1", window_tokens=300_000,
        skills=["a"], mcp=["m1"])
    override = context_budget.get_step_override(conn, "W1", "S1")
    assert override["window_tokens"] == 300_000
    assert override["skills"] == ["a"]
    assert override["mcp"] == ["m1"]

    context_budget.set_step_override(conn, "W1", "S1", window_tokens=240_000)
    override = context_budget.get_step_override(conn, "W1", "S1")
    assert override["window_tokens"] == 240_000
    assert override["skills"] == ["a"]

    context_budget.clear_step_override(conn, "W1", "S1")
    assert context_budget.get_step_override(conn, "W1", "S1") is None


def test_window_mismatch_sets_next_retry_override(env, monkeypatch):
    conn, wid = env
    _seed_evidence(conn, wid, "model_window_mismatch", {
        "runtime_reported_window": 300_000,
        "model_window": 200_000,
    })
    conn.commit()
    decision = _decision(
        context_fit_policy.ContextFitCause.MODEL_WINDOW_MISMATCH)
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: decision)

    result = context_fit_remediation.try_remediation(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step=_step_dict(conn, wid),
        run_row={"id": "R1", "context_rotation_count": 1},
        failure_class="context_overflow", reason="overflow",
        category="context_overflow", now=now_iso())
    conn.commit()

    assert result == "retried"
    override = context_budget.get_step_override(conn, wid, "S1")
    assert override["window_tokens"] == 300_000
    note = _step_dict(conn, wid)["failure_note"] or ""
    assert "窗口纠正" in note
    assert "300000" in note


def test_tool_catalog_oversize_sets_next_retry_catalog(env, monkeypatch):
    conn, wid = env
    _seed_evidence(conn, wid, "tool_catalog_oversize", {
        "tool_catalog_items": ["a", "b", "c", "d"],
        "tool_catalog_limit_items": 2,
    })
    conn.commit()
    decision = _decision(
        context_fit_policy.ContextFitCause.TOOL_CATALOG_OVERSIZE)
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: decision)

    result = context_fit_remediation.try_remediation(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step=_step_dict(conn, wid),
        run_row={"id": "R1", "context_rotation_count": 1},
        failure_class="context_overflow", reason="overflow",
        category="context_overflow", now=now_iso())
    conn.commit()

    assert result == "retried"
    override = context_budget.get_step_override(conn, wid, "S1")
    assert override["skills"] == ["a", "b"]
    assert override["mcp"] == []
    note = _step_dict(conn, wid)["failure_note"] or ""
    assert "工具目录" in note
    assert "角色权限与授权不变" in note


def test_remediation_override_agrees_across_engine_and_runtime(env, monkeypatch):
    """#397: the write goes through ContextBudget, so every reader agrees."""
    pytest.importorskip("anvil.graph")
    from anvil.services.context_engine import ContextEngineMixin
    from anvil.services.daemon_common import _Role
    from anvil.graph import nodes

    conn, wid = env
    _seed_evidence(conn, wid, "model_window_mismatch", {
        "runtime_reported_window": 300_000,
        "model_window": 200_000,
    })
    conn.commit()
    decision = _decision(
        context_fit_policy.ContextFitCause.MODEL_WINDOW_MISMATCH)
    monkeypatch.setattr(
        context_fit, "record_shadow_classification",
        lambda *args, **kwargs: decision)

    assert context_fit_remediation.try_remediation(
        conn, workflow_id=wid, wf={"task_id": "T1"},
        step=_step_dict(conn, wid),
        run_row={"id": "R1", "context_rotation_count": 1},
        failure_class="context_overflow", reason="overflow",
        category="context_overflow", now=now_iso()) == "retried"
    conn.commit()

    engine = ContextEngineMixin()
    engine.db_path = str(
        conn.execute("PRAGMA database_list").fetchone()["file"])
    role = _Role(role="dev", model_id="deepseek-flash[1m]",
                 current_run_id="R1")
    assert engine._resolved_budget(role).override_window == 300_000
    assert engine._context_window(role) == 300_000
    assert nodes._runtime_auto_compact_window(conn, {"id": "R1"}) == 300_000
