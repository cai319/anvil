"""Workflow metrics, planned/actual graphs and execution dossiers."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from anvil.db import connect
from anvil.services import dossier as dossier_service
from anvil.services import metrics
from anvil.services import reviews
from anvil.services import tasks as tasks_service
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso


def _conn(tmp_path):
    conn = connect(str(tmp_path / "m.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) VALUES ('T1','t','todo',?,?)",
        (now, now))
    for slug in ("qa", "lead"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    return conn


def _starter(step_id: str):
    return lambda role, task_id, prompt, step: {"id": f"run-{step_id}"}


def test_metrics_after_gate_and_decision(tmp_path):
    conn = _conn(tmp_path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "G1", "title": "评审", "role": "qa", "gate": True,
         "reviewer": "lead", "depends_on": ["S1"]},
    ]})
    wf_service.advance(conn, wf["id"], starter=_starter("S1"))
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=_starter("G1"))
    wf_service.submit_step(conn, wf["id"], "G1", "qa", "评审完成")
    wf_service.review_step(conn, wf["id"], "G1", True, "通过")
    m = metrics.compute(conn, wf["id"])
    assert m["steps"]["total"] == 2
    assert m["steps"]["done"] == 2
    assert m["steps"]["max_depth"] == 2
    assert m["gates"]["total"] == 1
    assert m["gates"]["pending"] == 0
    assert m["decisions"]["total"] == 1
    assert m["decisions"]["human"] == 1
    wf_row = conn.execute("SELECT status FROM workflows WHERE id=?", (wf["id"],)).fetchone()
    assert wf_row["status"] == "done"
    dossier = dossier_service.get(conn, wf["id"])
    assert dossier["digest"]
    assert dossier["metrics"]["steps"]["done"] == 2
    md = dossier_service.render_md(dossier)
    assert "执行档案" in md
    assert "G1" in md


def test_planned_actual_diff_includes_generated_slices(tmp_path):
    conn = _conn(tmp_path)
    definition = {
        "steps": [
            {"id": "P1", "title": "盘点切片", "role": "lead", "kind": "plan_slices"},
            {"id": "F1", "title": "最终报告", "role": "lead", "depends_on": ["P1"]},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "dev"},
            "verify": {"role": "qa"},
            "fix": {"role": "dev"},
            "verify2": {"role": "qa"},
            "decide": {"role": "lead"},
        },
        "weight": "strict",
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    wf_service.advance(conn, wf["id"], starter=_starter("P1"))
    wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", {
        "rationale": "按模块",
        "slices": [{"id": "auth", "title": "认证模块"}],
    })
    planned = metrics.planned_graph(conn, wf["id"])
    actual = metrics.actual_graph(conn, wf["id"])
    diff = metrics.graph_diff(conn, wf["id"])
    assert {n["step_id"] for n in planned["nodes"]} == {"P1", "F1"}
    assert len(actual["nodes"]) > len(planned["nodes"])
    assert any(n["source_step_id"] == "P1" for n in diff["added"])
    generated = [n for n in actual["nodes"] if n["source_step_id"] == "P1"]
    assert generated
    # Strict weight requires evidence on generated task steps.
    row = conn.execute(
        "SELECT evidence_required FROM workflow_steps WHERE workflow_id=? "
        "AND step_id=? ", (wf["id"], generated[0]["step_id"])).fetchone()
    assert row["evidence_required"] == 1


def test_active_duration_excludes_human_review_wait(tmp_path):
    conn = _conn(tmp_path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "G1", "title": "评审", "role": "qa", "gate": True,
         "reviewer": "lead"}]})
    wf_service.advance(conn, wf["id"], starter=_starter("G1"))
    wf_service.submit_step(conn, wf["id"], "G1", "qa", "完成")
    now = datetime.now(timezone.utc)
    created = (now - timedelta(hours=2)).isoformat()
    wait_start = (now - timedelta(hours=1)).isoformat()
    conn.execute("UPDATE workflows SET created_at=? WHERE id=?", (created, wf["id"]))
    conn.execute(
        "UPDATE workflow_steps SET submitted_at=? WHERE workflow_id=? AND step_id='G1'",
        (wait_start, wf["id"]))
    conn.execute("UPDATE gate_packets SET created_at=? WHERE workflow_id=?",
                 (wait_start, wf["id"]))
    conn.commit()
    wf_service.review_step(conn, wf["id"], "G1", True, "通过")
    m = metrics.compute(conn, wf["id"])
    assert 7190 <= m["duration_seconds"] <= 7210
    assert 3590 <= m["waiting"]["excluded_seconds"] <= 3610
    assert 3580 <= m["active_duration_seconds"] <= 3620
    assert m["waiting"]["active_seconds"] == round(m["active_duration_seconds"], 1)


def test_packet_refresh_preserves_human_wait(tmp_path):
    conn = _conn(tmp_path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "联合验收", "role": "pm", "kind": "decision",
         "decision_authority": "joint", "depends_on": ["S1"], "on_reject": ["S1"]},
    ]})
    wf_service.advance(conn, wf["id"], starter=_starter("S1"))
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    wf_service.advance(conn, wf["id"], starter=_starter("D1"))
    wf_service.decide_step(conn, wf["id"], "D1", "pm", True, "建议通过")
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=1)).isoformat()
    created = (now - timedelta(hours=2)).isoformat()
    conn.execute("UPDATE workflows SET created_at=? WHERE id=?", (created, wf["id"]))
    conn.execute(
        "UPDATE workflow_steps SET submitted_at=? WHERE workflow_id=? AND step_id='D1'",
        (old, wf["id"]))
    conn.execute("UPDATE gate_packets SET created_at=? WHERE workflow_id=?",
                 (old, wf["id"]))
    conn.execute("UPDATE decisions SET created_at=? WHERE workflow_id=?",
                 (old, wf["id"]))
    conn.commit()
    current = wf_service.get_workflow(conn, wf["id"])
    step = next(s for s in current["steps"] if s["step_id"] == "D1")
    reviews.ensure_packet(conn, current, step, created_by="human", force=True)
    refreshed = wf_service.get_workflow(conn, wf["id"])
    d1 = next(s for s in refreshed["steps"] if s["step_id"] == "D1")
    assert d1["submitted_at"] == old
    wf_service.decide_step(
        conn, wf["id"], "D1", "human", True, "确认",
        override_reason="人工确认")
    m = metrics.compute(conn, wf["id"])
    assert 3590 <= m["waiting"]["excluded_seconds"] <= 3610
    assert 3580 <= m["active_duration_seconds"] <= 3620


def test_token_totals_include_cache_and_task_level_runs(tmp_path):
    conn = _conn(tmp_path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]})
    wf_service.advance(conn, wf["id"], starter=_starter("S1"))
    wf_service.submit_step(conn, wf["id"], "S1", "dev", "完成")
    now = now_iso()
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, output_tokens, "
        "cache_read_tokens, cache_creation_tokens, recorded_at) VALUES "
        "('dev','T1','run-S1',100,20,30,5,?)", (now,))
    # Planner/final-review style run not attached to a workflow step.
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, output_tokens, "
        "cache_read_tokens, cache_creation_tokens, recorded_at) VALUES "
        "('cindy','T1',NULL,10,2,0,0,?)", (now,))
    conn.commit()
    m = metrics.compute(conn, wf["id"])
    t = m["tokens"]
    assert t["input_tokens"] == 100
    assert t["output_tokens"] == 20
    assert t["cache_read_tokens"] == 30
    assert t["total_tokens"] == 155
    assert t["task_input_tokens"] == 110
    assert t["task_total_tokens"] == 167
    assert t["task_records"] == 2


def test_legacy_decision_step_and_human_review_are_counted(tmp_path):
    conn = _conn(tmp_path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"},
        {"id": "D1", "title": "放行决策", "role": "pm", "kind": "decision",
         "depends_on": ["S1"], "on_reject": ["S1"]},
    ]})
    now = now_iso()
    later = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    conn.execute(
        "UPDATE workflow_steps SET status='approved', feedback='APPROVE：通过', "
        "ended_at=? WHERE workflow_id=? AND step_id IN ('S1','D1')", (now, wf["id"]))
    conn.execute(
        "UPDATE workflows SET status='done', finished_at=?, updated_at=? WHERE id=?",
        (later, later, wf["id"]))
    conn.commit()
    tasks_service.comment(conn, "T1", "human", "最终验收通过")
    # Simulate the task-level final review activity (no workflow decision row).
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES ('T1','human','review','{\"approve\": true}',?)", (now,))
    conn.commit()
    m = metrics.compute(conn, wf["id"])
    assert m["decisions"]["recorded"] == 0
    assert m["decisions"]["total"] == 1
    assert m["decisions"]["legacy"] == 1
    assert m["decisions"]["human"] == 0
    assert m["decisions"]["human_reviews"] == 1
    assert m["decisions"]["human_interventions"] == 1
    assert m["duration_seconds"] > 0


def test_light_weight_skips_fix_and_verify2(tmp_path):
    conn = _conn(tmp_path)
    definition = {
        "steps": [{"id": "P1", "title": "盘点切片", "role": "lead",
                   "kind": "plan_slices"}],
        "loop": {
            "from": "P1",
            "execute": {"role": "dev"},
            "verify": {"role": "qa"},
            "decide": {"role": "lead"},
        },
        "weight": "light",
    }
    wf = wf_service.create_workflow(conn, "T1", definition)
    wf_service.advance(conn, wf["id"], starter=_starter("P1"))
    wf = wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", {
        "slices": [{"id": "a", "title": "小改动"}]})
    ids = {s["step_id"] for s in wf["steps"]}
    assert "P1.a.execute" in ids
    assert "P1.a.verify" in ids
    assert "P1.a.decide" in ids
    assert "P1.a.fix" not in ids
    assert "P1.a.verify2" not in ids
    decide = next(s for s in wf["steps"] if s["step_id"] == "P1.a.decide")
    assert decide["depends_on"] == ["P1.a.verify"]
    assert set(decide["on_reject"]) == {"P1.a.execute", "P1.a.verify"}


def test_dossier_persisted_on_termination(tmp_path):
    conn = _conn(tmp_path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]})
    wf_service._terminate_running_workflow(conn, wf["id"], "人工终止", now_iso())
    conn.commit()
    row = conn.execute(
        "SELECT status, dossier_json FROM workflow_dossiers WHERE workflow_id=?",
        (wf["id"],)).fetchone()
    assert row is not None
    assert row["status"] == "terminated"
    assert "planned" in row["dossier_json"]


def test_metrics_and_dossier_exclude_loop_header(tmp_path):
    """loop header 是聚合节点，不是 slice/步骤，不计入步骤指标或执行档案。"""
    conn = _conn(tmp_path)
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]})
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "kind, status, slice_kind, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (wf["id"], "loop.header", "交付循环", "dev", "task", "approved",
         "loop_header", now_iso()))
    conn.commit()
    m = metrics.compute(conn, wf["id"])
    assert m["steps"]["total"] == 1
    dossier = dossier_service.get(conn, wf["id"])
    assert [s["step_id"] for s in dossier["steps"]] == ["S1"]


# ---- #293: acceptance-step rollout metrics --------------------------------

ACCEPT_DEF = {"steps": [
    {"id": "S1", "title": "执行审计", "role": "dev"},
    {"id": "D", "title": "放行复核", "role": "pm", "kind": "decision",
     "depends_on": ["S1"], "on_reject": ["S1"],
     "decision_authority": "human", "accepts_task": True},
]}


def test_acceptance_step_metrics_share_and_task_level_reviews(tmp_path):
    from anvil.services import planning_eval

    conn = _conn(tmp_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T2','normal','todo',?,?)", (now, now))
    conn.commit()
    accepted = wf_service.create_workflow(conn, "T1", ACCEPT_DEF)
    wf_service.create_workflow(conn, "T2", {"steps": [
        {"id": "S1", "title": "实现", "role": "dev"}]})
    for approve in (True, False):
        conn.execute(
            "INSERT INTO audit (task_id, action, payload_json, created_at) "
            "VALUES ('T1','review',?,?)",
            (json.dumps({"approve": approve}), now))
    conn.commit()

    m = metrics.acceptance_step_metrics(conn)
    assert m["acceptance_step"]["workflows_total"] == 2
    assert m["acceptance_step"]["workflows_with_acceptance_step"] == 1
    assert m["acceptance_step"]["workflow_share"] == 0.5
    assert m["acceptance_step"]["tasks_total"] == 2
    assert m["acceptance_step"]["tasks_with_acceptance_step"] == 1
    assert m["acceptance_step"]["task_share"] == 0.5
    assert m["task_level_reviews"]["total"] == 2
    assert m["task_level_reviews"]["approved"] == 1
    assert m["task_level_reviews"]["rejected"] == 1

    per_wf = metrics.compute(conn, accepted["id"])
    assert per_wf["acceptance_step"]["declared"] is True
    assert per_wf["acceptance_step"]["step_ids"] == ["D"]
    assert per_wf["task_level_reviews"] == 2

    production = planning_eval.production_metrics(conn)
    assert production["acceptance_step"]["workflows_with_acceptance_step"] == 1
    assert production["task_level_reviews"]["total"] == 2
