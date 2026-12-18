"""Workflow 增量修订 API：预览、草案、human 审批、驳回反馈。"""
from __future__ import annotations

from tests.inbox_support import sync_todos

import json

import pytest

from anvil.db import open_conn
from anvil.services import workflow as wf_service
from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers, task_payload

WF = {
    "steps": [
        {"id": "P1", "title": "切片计划", "role": "qa-role", "kind": "plan_slices"},
        {"id": "F1", "title": "最终报告", "role": "qa-role", "depends_on": ["P1"]},
    ],
    "loop": {
        "from": "P1",
        "execute": {"role": "auditor", "title": "执行"},
        "verify": {"role": "reviewer", "title": "验证"},
        "fix": {"role": "developer", "title": "修复"},
        "verify2": {"role": "reviewer", "title": "复验"},
        "decide": {"role": "lead", "title": "决策", "max_rework": 2},
    },
}
PLAN = {"rationale": "按模块切片", "slices": [
    {"id": "auth", "title": "认证", "scope_paths": ["src/auth/**"],
     "execute_steps": [{"id": "static", "title": "静态审计"}]},
    {"id": "pay", "title": "支付", "scope_paths": ["src/pay/**"],
     "execute_steps": [{"id": "static", "title": "静态审计"}]},
]}
# v1.88.0 (C8): a pure append is locally replannable and takes the
# revision_local_recovery shortcut. Include a benign future static patch so the
# draft/approval path is exercised instead of the pure-append shortcut.
INTENT = {"add_slices": [{
    "id": "auth2", "title": "认证补充", "scope_paths": ["src/auth/**"],
    "execute_steps": [{"id": "static", "title": "补充审计"}],
}], "patch_steps": [{"step_id": "F1", "fields": {"title": "最终报告"}}],
    "rationale": "认证还需一轮"}
PURE_APPEND_INTENT = {"add_slices": [{
    "id": "auth2", "title": "认证补充", "scope_paths": ["src/auth/**"],
    "execute_steps": [{"id": "static", "title": "补充审计"}],
}], "rationale": "认证还需一轮"}


async def _seed(client, app, tid="T-REV"):
    from anvil.services import roles as roles_service
    conn = open_conn(app.state.db_path)
    try:
        roles_service.create(
            conn, slug="qa-role", display_name="qa", definition={})
    finally:
        conn.close()
    r = await client.post(
        f"{API}/tasks", headers=auth_headers(),
        json={**task_payload(id=tid), "planner": "qa-role"})
    assert r.status_code == 201, r.text
    conn = open_conn(app.state.db_path)
    try:
        wf = wf_service.create_workflow(conn, tid, WF)
        wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
        wf_service.apply_slice_plan(conn, wf["id"], "P1", "qa-role", PLAN)
        conn.execute(
            "UPDATE workflow_steps SET status='approved' "
            "WHERE workflow_id=? AND cycle_key='auth'", (wf["id"],))
        conn.commit()
        wid = wf["id"]
    finally:
        conn.close()
    return wid


async def test_create_and_apply_safe_revision(client, app):
    wid = await _seed(client, app)
    r = await client.post(
        f"{API}/workflows/{wid}/revisions/preview", headers=auth_headers(),
        json={"intent": INTENT})
    assert r.status_code == 200, r.text
    assert r.json()["safe"] is True

    r = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": INTENT, "rationale": "切片反馈"})
    assert r.status_code == 201, r.text
    draft = r.json()
    assert draft["kind"] == "workflow_revision"
    assert draft["tree"]["impact"]["classification"] == "safe_loop"

    sync_todos(client)
    inbox = (await client.get(f"{API}/inbox", headers=human_headers())).json()
    item = next(i for i in inbox["items"] if i["id"] == f"draft:{draft['id']}")
    assert item["meta"]["draft_kind"] == "workflow_revision"
    assert item["meta"]["workflow_revision"]["impact"]["safe"] is True

    r = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft["id"]]})
    assert r.status_code == 200, r.text

    wf = (await client.get(f"{API}/workflows/{wid}", headers=auth_headers())).json()
    assert wf["execution_no"] == 1
    steps = {s["step_id"]: s for s in wf["steps"]}
    assert "P1.auth2.static" in steps
    assert steps["F1"]["depends_on"] == ["P1.auth2.decide"]


async def test_pure_append_revision_uses_local_replan_recovery(client, app):
    """v1.88.0 (C8): pure appends auto-replan locally instead of drafting."""
    wid = await _seed(client, app, "T-REV-LOCAL")
    r = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": PURE_APPEND_INTENT, "rationale": "补一轮"})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert "revision_local_recovery: replan" in detail
    assert "P1.pay.decide" in detail
    conn = open_conn(app.state.db_path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM board_drafts WHERE kind='workflow_revision'"
        ).fetchone()[0] == 0
        rows = conn.execute(
            "SELECT payload_json FROM audit WHERE action='interrupt.decision' "
            "AND task_id='T-REV-LOCAL'").fetchall()
        assert len(rows) == 1
        audit = json.loads(rows[0]["payload_json"])
        assert audit["disposition"] == "local_recovery"
        assert audit["recovery_action"] == "replan"
    finally:
        conn.close()


async def test_repeated_revision_submission_is_idempotent(client, app):
    """H5: retrying the same revision yields one draft and one notification."""
    wid = await _seed(client, app, "T-REV-IDEMPOTENT")
    body = {"intent": INTENT, "rationale": "切片反馈"}

    first = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(), json=body)
    assert first.status_code == 201, first.text
    second = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(), json=body)
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]

    sync_todos(client)
    inbox = (await client.get(f"{API}/inbox", headers=human_headers())).json()
    draft_items = [i for i in inbox["items"] if i["kind"] == "draft"]
    assert [i["id"] for i in draft_items] == [f"draft:{first.json()['id']}"]
    # v1.87.7: the parked L4 notice is not an inbox decision item.
    assert not any(i["kind"] == "notification" for i in inbox["items"])
    conn = open_conn(app.state.db_path)
    try:
        notices = conn.execute(
            "SELECT COUNT(*) AS n FROM human_todos WHERE kind='l4_notice' "
            "AND state='open'").fetchone()["n"]
    finally:
        conn.close()
    assert notices == 1


async def test_revision_requires_restart_is_rejected_at_creation(client, app):
    wid = await _seed(client, app, "T-REV-UNSAFE")
    conn = open_conn(app.state.db_path)
    conn.execute(
        "UPDATE workflow_steps SET status='approved' WHERE workflow_id=? AND step_id='F1'",
        (wid,))
    conn.commit()
    conn.close()

    r = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": INTENT})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["impact"]["classification"] == "requires_restart"
    assert any(b["step_id"] == "F1" for b in detail["impact"]["blocked_by"])


async def test_revision_stale_at_approval_returns_impact(client, app):
    wid = await _seed(client, app, "T-REV-STALE")
    r = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": INTENT})
    draft = r.json()
    conn = open_conn(app.state.db_path)
    conn.execute(
        "UPDATE workflow_steps SET status='running' WHERE workflow_id=? AND step_id='F1'",
        (wid,))
    conn.commit()
    conn.close()

    r = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft["id"]]})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["impact"]["classification"] == "stale"
    wf = (await client.get(f"{API}/workflows/{wid}", headers=auth_headers())).json()
    assert "P1.auth2.static" not in {s["step_id"] for s in wf["steps"]}


async def test_pending_revision_only_attached_to_its_base_workflow(client, app):
    wid = await _seed(client, app, "T-REV-BASE")
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, created_at, updated_at) "
            "VALUES ('wf-old-execution', 'T-REV-BASE', '{}', 'terminated', ?, ?)",
            (now_iso(), now_iso()))
        conn.commit()
    finally:
        conn.close()
    draft = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": INTENT, "rationale": "只针对当前执行"})
    assert draft.status_code == 201, draft.text

    old = (await client.get(f"{API}/workflows/wf-old-execution",
                            headers=auth_headers())).json()
    assert old.get("pending_revision") is None
    current = (await client.get(f"{API}/workflows/{wid}", headers=auth_headers())).json()
    assert current["pending_revision"]["draft_id"] == draft.json()["id"]


async def test_batch_approval_tasks_then_revision_does_not_500(client, app):
    """批量批准：先落 tasks 草案（未提交事务）再应用修订，不能撞 BEGIN IMMEDIATE。"""
    wid = await _seed(client, app, "T-REV-BATCH")
    r = await client.post(f"{API}/tasks", json=task_payload(id="T-BATCH"),
                          headers=auth_headers())
    assert r.status_code == 201, r.text
    tasks_draft = await client.post(f"{API}/board/drafts", headers=auth_headers(), json={
        "goal": "补一个子任务", "source_task": "T-BATCH", "kind": "tasks",
        "tree": {"children": [{"id": "T-BATCH-1", "title": "子任务", "role": "qa-role"}]},
    })
    assert tasks_draft.status_code == 201, tasks_draft.text
    rev_draft = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": INTENT, "rationale": "批量批准"})
    assert rev_draft.status_code == 201, rev_draft.text

    r = await client.post(f"{API}/board/drafts/approve", headers=human_headers(),
                          json={"draft_ids": [tasks_draft.json()["id"],
                                              rev_draft.json()["id"]]})
    assert r.status_code == 200, r.text
    wf = (await client.get(f"{API}/workflows/{wid}", headers=auth_headers())).json()
    assert "P1.auth2.static" in {s["step_id"] for s in wf["steps"]}
    child = await client.get(f"{API}/tasks/T-BATCH-1", headers=auth_headers())
    assert child.status_code == 200


async def test_revision_invalid_value_types_return_invalid_not_500(client, app):
    wid = await _seed(client, app, "T-REV-TYPES")
    cases = [
        {"remove_slices": 3},
        {"patch_steps": [{"step_id": "F1", "fields": {"depends_on": 3}}]},
    ]
    for intent in cases:
        r = await client.post(
            f"{API}/workflows/{wid}/revisions/preview", headers=auth_headers(),
            json={"intent": intent})
        assert r.status_code == 200, (intent, r.text)
        assert r.json()["classification"] == "invalid", (intent, r.json())
        assert r.json()["safe"] is False


async def test_revision_rejects_noop_and_malformed_slices(client, app):
    wid = await _seed(client, app, "T-REV-NOOP")
    cases = [
        {},
        {"add_slice": [{"id": "auth2"}]},        # 拼错键：不能被当成“无实际变更”
        {"add_slices": [5]},                      # 非对象条目
        {"update_slices": ["x"]},
    ]
    for intent in cases:
        r = await client.post(
            f"{API}/workflows/{wid}/revisions/preview", headers=auth_headers(),
            json={"intent": intent})
        assert r.status_code == 200, (intent, r.text)
        assert r.json()["classification"] == "invalid", (intent, r.json())
        assert r.json()["safe"] is False


async def test_full_workflow_draft_blocked_while_revision_pending(client, app):
    """修订待审时不允许再提交完整 workflow 草案，避免两个变更入口互相覆盖。"""
    wid = await _seed(client, app, "T-REV-DUP")
    r = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": INTENT, "rationale": "补充切片"})
    assert r.status_code == 201, r.text

    r = await client.post(
        f"{API}/board/drafts", headers=auth_headers(),
        json={"goal": "完整重规划", "kind": "workflow",
              "source_task": "T-REV-DUP",
              "tree": {"steps": [{"id": "S1", "title": "重做",
                                  "role": "qa-role"}]}})
    assert r.status_code == 409, r.text
    assert "pending" in r.text


async def test_revision_reject_feedback_wakes_planner(client, app):
    wid = await _seed(client, app, "T-REV-REJECT")
    r = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": INTENT, "rationale": "补充切片"})
    draft = r.json()
    r = await client.post(
        f"{API}/board/drafts/reject", headers=human_headers(),
        json={"draft_id": draft["id"], "feedback": "请先说明影响范围"})
    assert r.status_code == 200, r.text
    inbox = (await client.get(
        f"{API}/me/inbox", params={"task_id": "T-REV-REJECT"},
        headers=auth_headers())).json()
    assert any("请先说明影响范围" in i["text"] for i in inbox["items"])


async def test_task_force_submit_terminates_running_workflow(client, app):
    wid = await _seed(client, app, "T-FORCE")
    r = await client.post(
        f"{API}/tasks/T-FORCE/submit", headers=human_headers(),
        json={"summary": "人工强制收口", "force_terminate_workflow": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "in_review"
    wf = (await client.get(f"{API}/workflows/{wid}", headers=auth_headers())).json()
    assert wf["status"] == "terminated"


async def test_task_force_submit_supersedes_packet_but_does_not_close(
        client, app):
    """#290: force-submit to review terminates the run but must not close the
    task; the orphaned packet stops being actionable."""
    wid = await _seed(client, app, "T-FORCE-PKT")
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO gate_packets (id, task_id, workflow_id, execution_no, "
            "step_id, kind, status, authority, question, created_at) "
            "VALUES ('P-FORCE','T-FORCE-PKT',?,1,'F1','decision',"
            "'pending_human','human','q?',?)", (wid, now_iso()))
        conn.commit()
    finally:
        conn.close()

    r = await client.post(
        f"{API}/tasks/T-FORCE-PKT/submit", headers=human_headers(),
        json={"summary": "人工强制收口", "force_terminate_workflow": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "in_review"

    conn = open_conn(app.state.db_path)
    try:
        assert conn.execute(
            "SELECT status FROM tasks WHERE id='T-FORCE-PKT'"
        ).fetchone()[0] == "in_review"
        assert conn.execute(
            "SELECT status FROM gate_packets WHERE id='P-FORCE'"
        ).fetchone()[0] == "superseded"
        assert conn.execute(
            "SELECT COUNT(*) FROM audit WHERE task_id='T-FORCE-PKT' "
            "AND action='close_after_termination'").fetchone()[0] == 0
    finally:
        conn.close()


async def test_external_node_revision_api_roundtrip(client, app):
    wid = await _seed(client, app, "T-EXT")
    conn = open_conn(app.state.db_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug, display_name, home_path, definition_json, "
        "created_at, updated_at, enabled) VALUES (?,?,?,?,?,?,1)",
        ("fuzzer", "Fuzzer", "", "{}", now, now))
    conn.commit()
    conn.close()

    intent = {"external_nodes": [{
        "id": "dtfuzz", "title": "DT-Fuzz 验证", "role": "fuzzer",
        "depends_on": ["P1"], "target_slice_id": "pay",
        "acceptance": ["每个问题有复现或无法复现说明"],
    }]}
    r = await client.post(
        f"{API}/workflows/{wid}/revisions/preview", headers=auth_headers(),
        json={"intent": intent})
    assert r.status_code == 200, r.text
    assert r.json()["classification"] == "safe_external"

    r = await client.post(
        f"{API}/workflows/{wid}/revisions", headers=auth_headers(),
        json={"intent": intent, "rationale": "补 DT-Fuzz 验证"})
    assert r.status_code == 201, r.text
    draft = r.json()
    assert draft["tree"]["impact"]["classification"] == "safe_external"

    r = await client.post(
        f"{API}/board/drafts/approve", headers=human_headers(),
        json={"draft_ids": [draft["id"]]})
    assert r.status_code == 200, r.text

    wf = (await client.get(f"{API}/workflows/{wid}", headers=auth_headers())).json()
    steps = {s["step_id"]: s for s in wf["steps"]}
    # external node 的 kind/依赖重连属于 revision 领域不变量，由
    # tests/test_workflow_revision.py 拥有；API 只 smoke 新步骤已落库。
    assert steps["EXT.dtfuzz"]["status"] == "pending"


