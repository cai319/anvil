"""Cindy 规划前澄清 API：dispatch 路由、门禁、确认/跳过、stale。"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


async def _run_details(client, headers) -> list[dict]:
    """List runs as summaries, then read full detail for prompt assertions."""
    rows = (await client.get(f"{API}/runs", headers=headers)).json()
    return [(await client.get(f"{API}/runs/{row['id']}", headers=headers)).json()
            for row in rows]


@pytest.fixture
async def seeded(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "developer", "tester"):
        await client.post(
            f"{API}/roles", json=role_payload(slug), headers=auth_headers())


async def _create_task(client, tid: str = "T-CLAR") -> str:
    r = await client.post(
        f"{API}/tasks",
        json=task_payload(id=tid, assignees=["pm", "developer"]),
        headers=auth_headers())
    assert r.status_code == 201, r.text
    return tid


async def _dispatch(client, tid: str) -> dict:
    r = await client.post(f"{API}/tasks/{tid}/dispatch", headers=human_headers())
    assert r.status_code == 201, r.text
    return r.json()


def _brief(**overrides) -> dict:
    brief = {
        "goal": "实现登录",
        "true_intent": "让用户能安全登录",
        "non_goals": ["不做注册"],
        "constraints": ["沿用现有会话表"],
        "acceptance": ["登录成功返回 token"],
        "assumptions": ["已有用户表"],
        "open_questions": [],
        "weight": "standard",
        "weight_rationale": "中等风险",
        "plan_shape": "auto",
        "plan_shape_rationale": "按 scope 判断",
        "risks": ["会话固定"],
    }
    brief.update(overrides)
    return brief


async def test_dispatch_starts_clarification_and_blocks_drafts_and_runs(
        client, seeded):
    tid = await _create_task(client)
    body = await _dispatch(client, tid)
    assert body["mode"] == "clarifying"
    assert body["clarification"]["status"] == "in_progress"

    draft = await client.post(
        f"{API}/board/drafts", headers=human_headers(), json={
            "goal": "g", "source_task": tid, "kind": "workflow",
            "tree": {"steps": [
                {"id": "S1", "title": "实现", "role": "developer"}]},
        })
    assert draft.status_code == 409, draft.text
    assert "clarification" in draft.text

    run = await client.post(
        f"{API}/runs", json={"role_slug": "developer", "task_id": tid},
        headers=human_headers())
    assert run.status_code == 409, run.text


async def test_workspace_brief_preview_then_import_requires_human_and_confirm(
        client, seeded, tmp_path):
    """工作区 brief.json 不自动导入；human 查看后导入为草稿，仍需结构化确认。"""
    import json

    from anvil.services import task_workspace

    tid = await _create_task(client, "T-IMPORT")
    await _dispatch(client, tid)
    ws = task_workspace.path_for(tid)
    (ws / "brief.json").write_text(json.dumps(_brief()), encoding="utf-8")

    # agent 不能看/导入
    # 测试鉴权的 qa-role 是 human 旁路；这里用普通 agent 身份验证 human-only。
    agent_headers = auth_headers("developer")
    agent_preview = await client.get(
        f"{API}/tasks/{tid}/clarification/workspace-brief", headers=agent_headers)
    assert agent_preview.status_code in (401, 403)
    agent_import = await client.post(
        f"{API}/tasks/{tid}/clarification/import", headers=agent_headers,
        json={"reviewed": True, "brief": _brief()})
    assert agent_import.status_code in (401, 403)

    # human 先只读预览；DB 不变
    preview = await client.get(
        f"{API}/tasks/{tid}/clarification/workspace-brief", headers=human_headers())
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["exists"] is True and body["brief"]["goal"] == "实现登录"
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["brief"] is None

    # 未标记 reviewed 不能导入
    missing_review = await client.post(
        f"{API}/tasks/{tid}/clarification/import", headers=human_headers(),
        json={"brief": body["brief"]})
    assert missing_review.status_code == 422

    imported = await client.post(
        f"{API}/tasks/{tid}/clarification/import", headers=human_headers(),
        json={"reviewed": True, "brief": body["brief"]})
    assert imported.status_code == 200, imported.text
    result = imported.json()
    assert result["imported"] is True
    assert result["requires_confirmation"] is True
    assert result["clarification"]["status"] == "in_progress"
    assert result["clarification"]["brief"].get("confirmed_by") is None


async def test_mention_continues_clarification(client, seeded):
    tid = await _create_task(client)
    await _dispatch(client, tid)
    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "补充：必须支持 SSO"})
    assert r.status_code == 200, r.text

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["status"] == "in_progress"
    # human 主动补充/追问不消耗澄清轮次。
    assert state["round"] == 0

    runs = await _run_details(client, human_headers())
    clarify_runs = [x for x in runs if x.get("task_id") == tid
                    and x.get("origin") == "clarify"]
    assert len(clarify_runs) >= 2
    assert any("补充：必须支持 SSO" in (x.get("prompt") or "")
               for x in clarify_runs)


async def test_cindy_question_batches_consume_rounds(client, seeded):
    tid = await _create_task(client)
    await _dispatch(client, tid)
    marker = _LEDGER_MARKER
    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=auth_headers("cindy"),
        json={"target": "human", "message": f"请回答\n{marker}"})
    assert r.status_code == 200, r.text
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["round"] == 1

    # 普通进度 mention / 最终确认不消耗问题预算。
    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=auth_headers("cindy"),
        json={"target": "human", "message": "补充说明，不提问"})
    assert r.status_code == 200, r.text
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["round"] == 1

    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=auth_headers("cindy"),
        json={"target": "human", "message": f"还有问题\n{marker}"})
    assert r.status_code == 200, r.text
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["round"] == 2


@pytest.mark.asyncio
async def test_blocking_open_question_draft_gate_and_skip(
        client, seeded, app):
    from anvil.db import open_conn
    from anvil.services import brief_session

    tid = await _create_task(client, "T-BLOCK")
    await _dispatch(client, tid)
    blocked = {**_brief(), "open_questions": ["[阻塞] 证据不足时是否算完成？"]}
    draft = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": blocked})
    assert draft.status_code == 200, draft.text
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["blocking_open_questions"] == ["证据不足时是否算完成？"]
    assert [q["status"] for q in state["questions"]["blocking"]] == ["blocking"]
    assert state["can_confirm"] is False
    assert [(r["code"], r.get("question_ids")) for r in
            state["gate"]["reasons"]] == [
        ("blocking_questions", [state["questions"]["blocking"][0]["id"]])]

    rejected = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert rejected.status_code == 422, rejected.text
    assert "阻塞性开放问题" in rejected.text

    # Editing text can no longer close a blocking question; resolve it with a
    # server command (human edit evidence) instead.
    resolved = {**_brief(), "acceptance": ["报告区分已有证据与无法判断事项"]}
    conn = open_conn(app.state.db_path)
    try:
        qid = state["questions"]["blocking"][0]["id"]
        brief_session.resolve_question(
            conn, tid, qid, folded_into="acceptance", actor="human")
    finally:
        conn.close()
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": resolved})).status_code == 200
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirmed.status_code == 200, confirmed.text

    # 「直接规划」不会把未决项当作批准。
    tid2 = await _create_task(client, "T-SKIP-BLOCK")
    await _dispatch(client, tid2)
    assert (await client.put(
        f"{API}/tasks/{tid2}/clarification/draft", headers=human_headers(),
        json={"brief": blocked})).status_code == 200
    skipped = await client.post(
        f"{API}/tasks/{tid2}/clarification/skip", headers=human_headers(),
        json={"reason": "不再等待"})
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["clarification"]["status"] == "skipped"
    assert skipped.json()["clarification"]["can_confirm"] is False


async def test_confirm_starts_planner_with_brief(client, seeded):
    tid = await _create_task(client)
    await _dispatch(client, tid)
    draft = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    assert draft.status_code == 200, draft.text

    confirm = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirm.status_code == 200, confirm.text
    body = confirm.json()
    assert body["clarification"]["status"] == "confirmed"
    assert "[anvil:plan]" in body["run"]["prompt"]
    # 简报不再冻结进 run prompt：由上下文装配器冷唤醒时实时读取。
    assert "已确认任务简报" not in body["run"]["prompt"]
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["status"] == "confirmed"
    assert state["brief"]["goal"] == "实现登录"

    task = (await client.get(
        f"{API}/tasks/{tid}", headers=auth_headers())).json()
    assert task["workflow_weight"] == "standard"
    assert task["workflow_weight_source"] == "human"
    assert task["clarification_status"] == "confirmed"


async def test_skip_starts_planner_without_brief(client, seeded):
    tid = await _create_task(client)
    await _dispatch(client, tid)
    skip = await client.post(
        f"{API}/tasks/{tid}/clarification/skip", headers=human_headers(),
        json={"reason": "需求明确"})
    assert skip.status_code == 200, skip.text
    body = skip.json()
    assert body["clarification"]["status"] == "skipped"
    assert "[anvil:plan]" in body["run"]["prompt"]
    assert "已确认任务简报" not in body["run"]["prompt"]


async def test_task_change_marks_confirmed_brief_stale(client, seeded):
    tid = await _create_task(client)
    await _dispatch(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={})
    assert confirmed.status_code == 200, confirmed.text

    patch = await client.patch(
        f"{API}/tasks/{tid}", headers=human_headers(),
        json={"description": "改成新的描述"})
    assert patch.status_code == 200, patch.text
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["status"] == "stale"


def _agent_session(app, role: str, task_id: str) -> dict:
    """真实运行级 token：让 planner agent 走 CLI 的草稿写入路径。"""
    from anvil.db import open_conn
    from anvil.util import now_iso

    token = f"tok-{role}-{task_id}"
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, task_id, created_at, expires_at) "
            "VALUES (?,?,?,?,?)", (token, role, task_id, now_iso(), None))
        conn.commit()
    finally:
        conn.close()
    return {"X-Anvil-Session": token}


async def test_planner_agent_can_write_brief_draft(client, seeded, app):
    tid = await _create_task(client)
    await _dispatch(client, tid)
    headers = _agent_session(app, "cindy", tid)
    resp = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=headers,
        json={"brief": _brief()})
    assert resp.status_code == 200, resp.text
    assert resp.json()["brief"]["goal"] == "实现登录"


async def test_confirm_replaces_suspended_clarify_run(client, seeded, app):
    """确认时必须放弃挂起的 clarify run，并创建真正的 planner run。"""
    from anvil.db import open_conn

    tid = await _create_task(client)
    await _dispatch(client, tid)
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE runs SET status='suspended' WHERE task_id=? AND "
            "role_slug='cindy' AND origin='clarify'", (tid,))
        conn.commit()
    finally:
        conn.close()

    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={})
    assert confirmed.status_code == 200, confirmed.text
    assert "[anvil:plan]" in confirmed.json()["run"]["prompt"]

    conn = open_conn(app.state.db_path)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT status, origin, prompt FROM runs WHERE task_id=? "
            "AND role_slug='cindy' ORDER BY started_at", (tid,))]
    finally:
        conn.close()
    clarify_rows = [r for r in rows if r["origin"] == "clarify"]
    plan_rows = [r for r in rows if "[anvil:plan]" in (r["prompt"] or "")]
    assert clarify_rows and all(r["status"] == "abandoned" for r in clarify_rows)
    assert plan_rows


async def test_confirmed_weight_normalizes_workflow_draft(client, seeded):
    tid = await _create_task(client)
    await _dispatch(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"weight": "light", "plan_shape": "auto"})
    assert confirmed.status_code == 200, confirmed.text

    draft = await client.post(
        f"{API}/board/drafts", headers=human_headers(), json={
            "goal": "g", "source_task": tid, "kind": "workflow",
            "tree": {"weight": "strict", "steps": [
                {"id": "S1", "title": "需求", "role": "pm"},
                {"id": "S2", "title": "实现", "role": "developer",
                 "acceptance": ["登录成功返回 token"]},
                {"id": "D1", "title": "最终裁决", "role": "pm",
                 "kind": "decision", "depends_on": ["S2"],
                 "verifier_role": "tester", "on_reject": ["S2"],
                 "acceptance": ["登录成功返回 token"]},
            ]},
        })
    assert draft.status_code == 201, draft.text
    assert draft.json()["tree"]["weight"] == "light"


async def test_confirm_rejects_legacy_slices_shape(client, seeded):
    tid = await _create_task(client, "T-SHAPE")
    await _dispatch(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    resp = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"plan_shape": "slices"})
    assert resp.status_code == 422, resp.text
    assert "plan_shape" in resp.text


async def test_confirm_accepts_loop_shape(client, seeded):
    tid = await _create_task(client, "T-LOOP")
    await _dispatch(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    resp = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"plan_shape": "loop", "accept_open": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["clarification"]["plan_shape"] == "loop"


async def test_legacy_slices_brief_reads_as_loop(client, seeded, app):
    import json

    from anvil.db import open_conn

    tid = await _create_task(client, "T-LEGACY")
    await _dispatch(client, tid)
    conn = open_conn(app.state.db_path)
    try:
        brief = _brief()
        brief["plan_shape"] = "slices"
        conn.execute(
            "UPDATE tasks SET clarification_status='confirmed', "
            "intent_brief_json=? WHERE id=?",
            (json.dumps(brief, ensure_ascii=False), tid))
        conn.commit()
    finally:
        conn.close()
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["plan_shape"] == "loop"
    assert state["brief"]["plan_shape"] == "loop"
    assert state["ready"] is True


async def test_clarify_flag_only_during_clarification_and_questions_remain_actionable(
        client, seeded):
    """澄清期问题带 clarify 标记；确认后普通问题块仍按需要回复保存并可渲染。"""
    tid = await _create_task(client, "T-QFLAG")
    await _dispatch(client, tid)
    question = (
        "请确认范围\n\n```anvil-questions\n"
        '{"questions":[{"text":"选哪个？","options":'
        '[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],"recommend":"A"}]}'
        "\n```")
    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=auth_headers("pm"),
        json={"target": "human", "message": question})
    assert r.status_code == 200, r.text
    timeline = (await client.get(
        f"{API}/tasks/{tid}/timeline", headers=auth_headers())).json()["items"]
    clarify_rows = [e for e in timeline
                    if e.get("kind") == "mention"
                    and e.get("payload", {}).get("clarify") is True]
    assert len(clarify_rows) == 1

    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    confirm = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirm.status_code == 200, confirm.text

    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=auth_headers("pm"),
        json={"target": "human", "message": question})
    assert r.status_code == 200, r.text
    timeline = (await client.get(
        f"{API}/tasks/{tid}/timeline", headers=auth_headers())).json()["items"]
    after = [e for e in timeline
             if e.get("kind") == "mention"
             and (e.get("payload") or {}).get("message") == question][-1]
    # 不再是澄清期消息，但结构化问题自动视为需要回复。
    assert after["payload"].get("clarify") is not True
    assert after["payload"].get("reply_required") is True


async def test_clarification_progress_mention_is_a_notification(client, seeded):
    """Clarify 只是上下文：澄清期不含问题块的进度消息不强制回复。"""
    tid = await _create_task(client, "T-CLAR-PROGRESS")
    await _dispatch(client, tid)
    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=auth_headers("cindy"),
        json={"target": "human", "message": "补充说明：进度正常，不提问"})
    assert r.status_code == 200, r.text

    timeline = (await client.get(
        f"{API}/tasks/{tid}/timeline", headers=auth_headers())).json()["items"]
    row = next(e for e in timeline
               if e["kind"] == "mention"
               and e["payload"].get("message") == "补充说明：进度正常，不提问")
    payload = row["payload"]
    assert payload["clarify"] is True
    assert payload["reply_required"] is False
    assert payload["park_run"] is False


@pytest.mark.asyncio
async def test_timeline_resolves_legacy_human_mention_flags(client, app, seeded):
    """Legacy timeline rows expose resolved flags; the frontend stops inferring."""
    tid = await _create_task(client, "T-TL-LEGACY")
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
            "VALUES (?,?,?,?,?)",
            (tid, "pm", "mention",
             json.dumps({"target": "human", "message": "进度：已完成第一步"}),
             now_iso()))
        conn.commit()
    finally:
        conn.close()

    timeline = (await client.get(
        f"{API}/tasks/{tid}/timeline", headers=auth_headers())).json()["items"]
    row = next(e for e in timeline if e["kind"] == "mention")
    assert row["payload"]["reply_required"] is False
    assert row["payload"]["park_run"] is True
    assert row["payload"]["intent"] == "notify"


async def test_human_reply_to_cindy_restarts_planning_with_constraint(
        client, seeded):
    tid = await _create_task(client, "T-PLAN-REPLY")
    await _dispatch(client, tid)
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})).status_code == 200
    assert (await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})).status_code == 200

    reply = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy",
              "message": "B1 选 A：报告写明无法判断即可，继续规划"})
    assert reply.status_code == 200, reply.text

    runs = await _run_details(client, human_headers())
    planner_runs = [r for r in runs if r.get("task_id") == tid
                    and "[anvil:plan]" in (r.get("prompt") or "")]
    assert planner_runs
    assert any("B1 选 A" in (r.get("prompt") or "") for r in planner_runs)


# ---- 确认后编辑简报：源头处理 ---------------------------------------------


async def _confirm_brief(client, tid: str) -> None:
    """走完 dispatch → draft → confirm，留下一个活跃的 planner run。"""
    await _dispatch(client, tid)
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})).status_code == 200
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirmed.status_code == 200, confirmed.text


def _fail_planner_run(app, tid: str) -> None:
    """把确认后创建的 planner run 模拟成已失败、仍待自动恢复。"""
    from anvil.db import open_conn
    from anvil.util import now_iso

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE runs SET status='failed', ended_at=? WHERE task_id=? "
            "AND stage='planning' AND status IN "
            "('created','projecting','running','suspended','submitted',"
            "'reviewing','failed')", (now_iso(), tid))
        conn.commit()
    finally:
        conn.close()


def _set_planner_status(app, tid: str, status: str) -> None:
    from anvil.db import open_conn

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "UPDATE runs SET status=?, ended_at=NULL WHERE task_id=? "
            "AND stage='planning'", (status, tid))
        conn.commit()
    finally:
        conn.close()


def _task_runs(app, tid: str) -> list[dict]:
    from anvil.db import open_conn

    conn = open_conn(app.state.db_path)
    try:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM runs WHERE task_id=? ORDER BY started_at, rowid",
            (tid,))]
    finally:
        conn.close()


def _add_workflow(app, tid: str) -> None:
    from anvil.db import open_conn
    from anvil.util import now_iso

    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO workflows (id,task_id,definition_json,status,created_at,"
            "updated_at) VALUES (?,?,?,?,?,?)",
            (f"WF-{tid}", tid, "{}", "active", now, now))
        conn.commit()
    finally:
        conn.close()


async def test_edit_confirmed_brief_supersedes_failed_planner_and_starts_new(
        client, seeded, app):
    """无 workflow：失败 planner run 被取代，直接新起规划；响应仍是澄清状态。"""
    from anvil.db import open_conn
    from anvil.util import now_iso

    tid = await _create_task(client, "T-EDIT-SRC")
    await _confirm_brief(client, tid)
    _fail_planner_run(app, tid)

    conn = open_conn(app.state.db_path)
    try:
        old_planner_id = conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND stage='planning'",
            (tid,)).fetchone()["id"]
    finally:
        conn.close()

    # 这些 failed run 不是 planning run，必须保持不动。
    conn = open_conn(app.state.db_path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,origin,step_id,"
            "started_at,ended_at) VALUES ('R-STEP',?,?,'failed','mention','S1',?,?)",
            ("developer", tid, now, now))
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,origin,stage,"
            "started_at,ended_at) VALUES ('R-CLAR',?,?,'failed','clarify','clarify',?,?)",
            ("cindy", tid, now, now))
        conn.commit()
    finally:
        conn.close()

    edited = _brief(acceptance=["登录成功返回 token 且写明过期时间"])
    resp = await client.put(
        f"{API}/tasks/{tid}/clarification/brief", headers=human_headers(),
        json={"brief": edited})
    assert resp.status_code == 200, resp.text
    state = resp.json()
    assert state["status"] == "confirmed"
    assert state["brief"]["acceptance"] == ["登录成功返回 token 且写明过期时间"]
    # API 契约不变：成功响应仍是澄清状态，而不是 run。
    assert "run" not in state

    runs = _task_runs(app, tid)
    old_planner = next(r for r in runs if r["id"] == old_planner_id)
    assert old_planner["status"] == "failed"
    assert old_planner["recovery_exhausted"] == 1
    # v1.81 #282: the failed run was pinned to the version it planned against.
    assert old_planner["brief_version"] == 2
    assert next(r for r in runs if r["id"] == "R-STEP")["recovery_exhausted"] == 0
    assert next(r for r in runs if r["id"] == "R-CLAR")["recovery_exhausted"] == 0

    # 新的 planner run 已创建；即使它自己也失败，也只有旧的被取代。
    planner_runs = [r for r in runs if r["stage"] == "planning"]
    assert len(planner_runs) == 2
    new_planner = next(r for r in planner_runs if r["id"] != old_planner_id)
    assert "[anvil:plan]" in (new_planner["prompt"] or "")
    assert new_planner["recovery_exhausted"] == 0
    # The source-handling replan (#279) carries the newly edited version.
    assert new_planner["brief_version"] == 3

    conn = open_conn(app.state.db_path)
    try:
        payloads = [row["payload_json"] for row in conn.execute(
            "SELECT payload_json FROM events WHERE task_id=? "
            "AND event_type='run.recovery_exhausted' "
            "AND run_id=?", (tid, old_planner_id))]
    finally:
        conn.close()
    assert payloads and all("brief_edited" in payload for payload in payloads)


async def test_edit_confirmed_brief_with_workflow_only_updates_brief(
        client, seeded, app):
    """已有 workflow：只更新简报，不自动新起规划；失败 planner run 仍被取代。"""
    tid = await _create_task(client, "T-EDIT-WF")
    await _confirm_brief(client, tid)
    _fail_planner_run(app, tid)
    _add_workflow(app, tid)

    edited = _brief(acceptance=["登录成功返回 token 且写明过期时间"])
    resp = await client.put(
        f"{API}/tasks/{tid}/clarification/brief", headers=human_headers(),
        json={"brief": edited})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "confirmed"
    assert "run" not in resp.json()

    runs = _task_runs(app, tid)
    failed_planner = [r for r in runs
                      if r["stage"] == "planning" and r["status"] == "failed"]
    assert len(failed_planner) == 1
    assert failed_planner[0]["recovery_exhausted"] == 1
    # 没有新起第二个 planner run。
    assert len([r for r in runs if r["stage"] == "planning"]) == 1


async def test_edit_confirmed_brief_keeps_active_run_guard(client, seeded, app):
    """有活跃 run 时仍拒绝编辑。"""
    tid = await _create_task(client, "T-EDIT-ACTIVE")
    await _confirm_brief(client, tid)
    # 测试环境的 spawn 会立即失败；显式恢复一个活跃 run 验证守卫。
    _set_planner_status(app, tid, "running")

    resp = await client.put(
        f"{API}/tasks/{tid}/clarification/brief", headers=human_headers(),
        json={"brief": _brief(acceptance=["新验收"])})
    assert resp.status_code == 409, resp.text
    assert "active" in resp.text

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["brief"]["acceptance"] == ["登录成功返回 token"]


async def test_edit_confirmed_brief_keeps_pending_draft_guard(client, seeded, app):
    """有 pending 草案时仍拒绝编辑。"""
    from anvil.db import open_conn
    from anvil.util import new_id, now_iso

    tid = await _create_task(client, "T-EDIT-DRAFT")
    await _confirm_brief(client, tid)
    _fail_planner_run(app, tid)

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO board_drafts (id,goal,tree_json,status,created_at,"
            "source_task,kind) VALUES (?,?,?,?,?,?,?)",
            (new_id(), "g", "{}", "pending", now_iso(), tid, "workflow"))
        conn.commit()
    finally:
        conn.close()

    resp = await client.put(
        f"{API}/tasks/{tid}/clarification/brief", headers=human_headers(),
        json={"brief": _brief(acceptance=["新验收"])})
    assert resp.status_code == 409, resp.text
    assert "pending" in resp.text


async def test_edited_brief_failed_planner_is_not_auto_recovered(
        client, seeded, app):
    """被取代的失败 planner run 不会被自动恢复路径再次处理。"""
    from anvil.db import open_conn
    from anvil.scheduler import Scheduler

    tid = await _create_task(client, "T-EDIT-NORECOVER")
    await _confirm_brief(client, tid)
    _fail_planner_run(app, tid)

    conn = open_conn(app.state.db_path)
    try:
        old_id = conn.execute(
            "SELECT id FROM runs WHERE task_id=? AND stage='planning' "
            "AND status='failed'", (tid,)).fetchone()["id"]
    finally:
        conn.close()

    resp = await client.put(
        f"{API}/tasks/{tid}/clarification/brief", headers=human_headers(),
        json={"brief": _brief(acceptance=["登录成功返回 token 且写明过期时间"])})
    assert resp.status_code == 200, resp.text

    conn = open_conn(app.state.db_path)
    try:
        # 让失败恢复查询认为任务可恢复，验证耗尽标记真的挡住了旧 run。
        conn.execute("UPDATE tasks SET status='in_progress' WHERE id=?", (tid,))
        conn.commit()
        Scheduler(app.state.db_path, None)._recover_failed_runs(conn)
        old = conn.execute(
            "SELECT recovery_exhausted, recovered_by FROM runs WHERE id=?",
            (old_id,)).fetchone()
        recovered_of_old = conn.execute(
            "SELECT COUNT(*) AS n FROM runs WHERE recovery_of_run_id=?",
            (old_id,)).fetchone()["n"]
    finally:
        conn.close()

    assert old["recovery_exhausted"] == 1
    assert not old["recovered_by"]
    assert recovered_of_old == 0


# ---- #348 Clarification Ledger：写入 → 读接口 → 权限 ------------------------

_LEDGER_MARKER = (
    '```anvil-questions\n{"questions":[{"id":"scope","text":"范围？",'
    '"dimension":"constraints","blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
    '"recommend":"A","why":"先定边界"}]}\n```')
_MALFORMED = "```anvil-questions\n{不是合法 JSON}\n```"


async def _post_cindy_questions(client, tid: str, message: str, *, headers=None):
    r = await client.post(
        f"{API}/tasks/{tid}/mention",
        headers=headers or auth_headers("cindy"),
        json={"target": "human", "message": f"请回答\n{message}"})
    assert r.status_code == 200, r.text
    return r


async def test_clarification_ledger_visible_end_to_end(client, seeded):
    tid = await _create_task(client, "T-LEDGER")
    await _dispatch(client, tid)
    await _post_cindy_questions(client, tid, _LEDGER_MARKER)

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["round"] == 1
    assert state["ledger"]["rounds"] == 1
    assert state["ledger"]["questions"] == 1
    assert state["ledger"]["has_records"] is True

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["task_id"] == tid
    assert ledger["summary"]["rounds"] == 1
    assert ledger["truncated"] is False
    [round_] = ledger["rounds"]
    assert round_["round"] == 1
    [question] = round_["questions"]
    assert question["question_id"] == "scope"
    assert question["text"] == "范围？"
    assert question["recommended"] == "A"
    assert question["options"] == [
        {"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]


async def test_malformed_question_block_creates_no_ledger_round(client, seeded):
    tid = await _create_task(client, "T-LEDGER-BAD")
    await _dispatch(client, tid)
    await _post_cindy_questions(client, tid, _MALFORMED)

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["round"] == 0
    assert state["ledger"]["has_records"] is False
    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["rounds"] == []


async def test_duplicate_delivery_in_same_run_is_idempotent(client, seeded, app):
    tid = await _create_task(client, "T-LEDGER-DUP")
    await _dispatch(client, tid)
    from anvil.db import open_conn
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, origin, started_at) "
            "VALUES (?,?,?,?,?,?)",
            ("run-dup", "cindy", tid, "running", "clarify", now_iso()))
        conn.execute(
            "INSERT INTO sessions (token, role_slug, run_id, task_id, "
            "created_at, expires_at) VALUES (?,?,?,?,?,?)",
            ("tok-dup", "cindy", "run-dup", tid, now_iso(), None))
        conn.commit()
    finally:
        conn.close()

    headers = {"X-Anvil-Session": "tok-dup"}
    await _post_cindy_questions(client, tid, _LEDGER_MARKER, headers=headers)
    await _post_cindy_questions(client, tid, _LEDGER_MARKER, headers=headers)

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["summary"]["rounds"] == 1
    assert len(ledger["rounds"]) == 1


async def test_structured_answer_links_choice_and_acceptance(client, seeded):
    tid = await _create_task(client, "T-ANSWER")
    await _dispatch(client, tid)
    await _post_cindy_questions(client, tid, _LEDGER_MARKER)

    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "回答：A",
              "answers": [{"question_id": "scope", "option": "A"}]})
    assert r.status_code == 200, r.text

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["ledger"]["answered"] == 1
    assert state["ledger"]["unanswered"] == 0
    assert state["ledger"]["recommendations_accepted"] == 1

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    [question] = ledger["rounds"][0]["questions"]
    assert question["answer"]["chosen_option"] == "A"
    assert question["answer"]["accepted_recommendation"] is True
    assert question["answer"]["unlinked"] is False


async def test_free_text_answer_is_unlinked(client, seeded):
    tid = await _create_task(client, "T-ANSWER-TEXT")
    await _dispatch(client, tid)
    await _post_cindy_questions(client, tid, _LEDGER_MARKER)

    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "我觉得直接用 PostgreSQL"})
    assert r.status_code == 200, r.text

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["summary"]["answered"] == 0
    assert ledger["summary"]["unanswered"] == 1
    assert ledger["summary"]["unlinked"] == 1
    assert ledger["rounds"][0]["questions"][0]["answer"] is None
    [unlinked] = ledger["rounds"][0]["unlinked_answers"]
    assert unlinked["unlinked"] is True
    assert "PostgreSQL" in unlinked["free_text"]


async def test_partial_answers_leave_other_question_unanswered(client, seeded):
    tid = await _create_task(client, "T-ANSWER-PART")
    await _dispatch(client, tid)
    two = (
        "```anvil-questions\n"
        '{"questions":['
        '{"id":"scope","text":"范围？","dimension":"constraints","blocking":false,'
        '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
        '"recommend":"A"},'
        '{"id":"stack","text":"技术栈？","dimension":"acceptance",'
        '"blocking":false,'
        '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],'
        '"recommend":"C"}'
        "]}\n```")
    await _post_cindy_questions(client, tid, two)

    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "回答：B",
              "answers": [{"question_id": "scope", "option": "B"}]})
    assert r.status_code == 200, r.text

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["summary"]["questions"] == 2
    assert ledger["summary"]["answered"] == 1
    assert ledger["summary"]["unanswered"] == 1
    assert ledger["summary"]["recommendations_accepted"] == 0
    first, second = ledger["rounds"][0]["questions"]
    assert first["answer"]["accepted_recommendation"] is False
    assert second["answer"] is None


async def test_invalid_answers_payload_is_rejected(client, seeded):
    tid = await _create_task(client, "T-ANSWER-BAD")
    await _dispatch(client, tid)
    r = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "x", "answers": "not-a-list"})
    assert r.status_code == 400, r.text


async def test_clarification_ledger_read_is_task_scoped(client, seeded, app):
    tid_a = await _create_task(client, "T-LEDGER-A")
    await _dispatch(client, tid_a)
    tid_b = await _create_task(client, "T-LEDGER-B2")
    await _dispatch(client, tid_b)
    await _post_cindy_questions(client, tid_a, _LEDGER_MARKER)

    # 绑定到任务 A 的真实角色 token 不能读取任务 B。
    bound = _agent_session(app, "cindy", tid_a)
    forbidden = await client.get(
        f"{API}/tasks/{tid_b}/clarification/ledger", headers=bound)
    assert forbidden.status_code == 403, forbidden.text

    # 未绑定任务、也不是参与者的角色 token 不能读取任务 A。
    from anvil.db import open_conn
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (token, role_slug, task_id, created_at, "
            "expires_at) VALUES (?,?,?,?,?)",
            ("tok-outsider", "tester", None, now_iso(), None))
        conn.commit()
    finally:
        conn.close()
    outsider = {"X-Anvil-Session": "tok-outsider"}
    denied = await client.get(
        f"{API}/tasks/{tid_a}/clarification/ledger", headers=outsider)
    assert denied.status_code == 403, denied.text

    # human 与任务参与者可读。
    assert (await client.get(
        f"{API}/tasks/{tid_a}/clarification/ledger",
        headers=human_headers())).status_code == 200
    assert (await client.get(
        f"{API}/tasks/{tid_a}/clarification/ledger",
        headers=bound)).status_code == 200


# ---- #352 维度覆盖与 strict 未覆盖警告 -------------------------------------

_DIMENSION_MARKER = (
    '```anvil-questions\n'
    '{"questions":['
    '{"id":"goal-q","text":"目标？","dimension":"goal","blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],"recommend":"A"},'
    '{"id":"con-q","text":"约束？","dimension":"constraints","blocking":false,'
    '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],"recommend":"C"},'
    '{"id":"risk-q","text":"风险？","dimension":"risks","blocking":false,'
    '"options":[{"key":"E","text":"戊"},{"key":"F","text":"己"}],"recommend":"E"}'
    "]}\n```")


async def test_strict_task_coverage_gaps_block_confirmation(
        client, seeded):
    tid = await _create_task(client, "T-COVER-STRICT")
    await _dispatch(client, tid)
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(weight="strict")})).status_code == 200
    await _post_cindy_questions(client, tid, _DIMENSION_MARKER)
    answer = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "回答：A",
              "answers": [{"question_id": "goal-q", "option": "A"}]})
    assert answer.status_code == 200, answer.text

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["ledger"]["covered_dimensions"] == ["goal"]
    assert state["ledger"]["coverage_warnings"] == [
        "constraints", "risks", "acceptance"]
    assert state["coverage"] == {
        "measurable": True,
        "covered": ["goal"],
        "gaps": [
            {"dimension": "constraints", "reason": "no_answered_question"},
            {"dimension": "risks", "reason": "no_answered_question"},
            {"dimension": "acceptance", "reason": "no_answered_question"},
        ],
        "unclassified_questions": 0,
    }
    assert state["ledger"]["coverage"] == state["coverage"]

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["summary"]["covered_dimensions"] == ["goal"]
    assert ledger["summary"]["coverage_warnings"] == [
        "constraints", "risks", "acceptance"]
    assert ledger["summary"]["coverage"] == state["coverage"]

    assert not state["gate"]["can_confirm"]
    assert not state["can_skip"]
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirmed.status_code == 422, confirmed.text
    assert "结构化" in confirmed.text


async def test_non_strict_task_has_no_coverage_warning(client, seeded):
    tid = await _create_task(client, "T-COVER-STANDARD")
    await _dispatch(client, tid)
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(weight="standard")})).status_code == 200
    await _post_cindy_questions(client, tid, _DIMENSION_MARKER)
    answer = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "回答：A",
              "answers": [{"question_id": "goal-q", "option": "A"}]})
    assert answer.status_code == 200, answer.text

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["summary"]["covered_dimensions"] == ["goal"]
    assert ledger["summary"]["coverage_warnings"] == []


async def test_historical_all_other_coverage_is_unmeasurable_via_api(
        client, seeded, app):
    from anvil.db import open_conn

    tid = await _create_task(client, "T-COVER-LEGACY")
    await _dispatch(client, tid)
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(weight="strict")})).status_code == 200

    conn = open_conn(app.state.db_path)
    try:
        stamp = now_iso()
        round_id = "legacy-round-1"
        conn.execute(
            "INSERT INTO clarification_rounds "
            "(id,task_id,round_no,run_id,source_activity_id,format_valid,"
            " diagnostic,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (round_id, tid, 1, "legacy-run", None, 1, None, stamp))
        for ordinal in range(1, 4):
            qid = f"old{ordinal}"
            conn.execute(
                "INSERT INTO clarification_questions "
                "(id,round_id,task_id,question_id,ordinal,text,dimension,"
                " blocking,options_json,recommended,why,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"qrow-{ordinal}", round_id, tid, qid, ordinal,
                 f"历史问题{ordinal}", "other", None,
                 '[{"key":"A","text":"甲"},{"key":"B","text":"乙"}]',
                 "A", None, stamp))
            conn.execute(
                "INSERT INTO clarification_answers "
                "(id,task_id,round_id,question_id,answer_key,chosen_option,"
                " free_text,source_activity_id,accepted_recommendation,"
                " unlinked,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (f"arow-{ordinal}", tid, round_id, qid, f"q:{qid}", "A",
                 None, None, 1, 0, stamp))
        conn.commit()
    finally:
        conn.close()

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["coverage"] == {
        "measurable": False,
        "covered": [],
        "gaps": [],
        "unclassified_questions": 3,
    }
    assert state["ledger"]["covered_dimensions"] == []
    assert state["ledger"]["coverage_warnings"] == []
    assert state["ledger"]["coverage"] == state["coverage"]

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["summary"]["coverage"] == state["coverage"]
    assert ledger["summary"]["coverage_warnings"] == []


# ---- #353 startup backfill -------------------------------------------------

def test_app_startup_backfills_historical_clarification(tmp_path):
    """An existing DB with pre-ledger history is backfilled during startup."""
    from anvil import db
    from anvil.services import ledger as ledger_service
    from tests.conftest import app_factory

    path = str(tmp_path / "history.db")
    conn = db.connect(path)
    try:
        now = now_iso()
        conn.execute(
            "INSERT INTO tasks (id,title,type,status,created_at,updated_at,"
            "tags_json,planner) VALUES (?,?,?,?,?,?,?,?)",
            ("T-HIST", "历史任务", "feature", "todo", now, now, "[]", "cindy"))
        conn.execute(
            "INSERT INTO events (ts,event_type,task_id,actor_type,actor,"
            "payload_json) VALUES (?,?,?,?,?,?)",
            ("2026-01-01T00:00:00+00:00", "clarification.started", "T-HIST",
             "human", "human", "{}"))
        ledger_service.emit_activity(
            conn, kind="mention", task_id="T-HIST", role_slug="cindy",
            run_id="r1",
            payload={"target": "human", "message": _LEDGER_MARKER},
            now="2026-01-01T00:00:01+00:00")
        conn.commit()
    finally:
        conn.close()

    app = app_factory.create_app(
        {"db_url": f"sqlite+aiosqlite:///{path}", "test_auth": True})
    conn = open_conn(app.state.db_path)
    try:
        rounds = conn.execute(
            "SELECT COUNT(*) AS n FROM clarification_rounds "
            "WHERE task_id='T-HIST'").fetchone()["n"]
        assert rounds == 1
        projected = conn.execute(
            "SELECT clarification_round FROM tasks WHERE id='T-HIST'"
        ).fetchone()["clarification_round"]
        assert projected == 1
    finally:
        conn.close()


async def test_brief_draft_deltas_exposed_in_ledger_api(client, seeded):
    """#350：草稿保存的字段变化通过读接口暴露，并归属当前轮次。"""
    tid = await _create_task(client, "T-DELTA")
    await _dispatch(client, tid)

    # v1 还没有问题轮次：差异保持未归属。
    first = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": {
            "goal": "实现登录",
            "assumptions": ["已有用户表"],
            "risks": ["会话固定"],
        }})
    assert first.status_code == 200, first.text

    await _post_cindy_questions(client, tid, _LEDGER_MARKER)  # 第 1 轮

    second = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": {
            "goal": "实现登录",
            "assumptions": ["已有用户表", "支持 SSO"],
        }})
    assert second.status_code == 200, second.text

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    summary = state["ledger"]
    assert summary["brief_changes"] == 5
    assert summary["assumption_changes"] == 2
    assert summary["risk_changes"] == 2

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    [round_] = ledger["rounds"]
    changes = {c["field"]: c for c in round_["brief_changes"]}
    assert set(changes) == {"assumptions", "risks"}
    assert changes["assumptions"]["change_type"] == "changed"
    assert changes["assumptions"]["old_value"] == ["已有用户表"]
    assert changes["assumptions"]["new_value"] == ["已有用户表", "支持 SSO"]
    assert changes["risks"]["change_type"] == "removed"
    assert changes["risks"]["new_value"] == []

    # v1 的差异没有当前轮次，保持未归属。
    unattached = {c["field"]: c for c in ledger["unattached_brief_changes"]}
    assert set(unattached) == {"goal", "assumptions", "risks"}
    assert unattached["goal"]["change_type"] == "added"
    assert unattached["goal"]["new_value"] == "实现登录"


# ---- #354 任务级澄清指标：读接口暴露、无总分、任务隔离 ---------------------

_DIMENSION_QUESTIONS = (
    "```anvil-questions\n"
    '{"questions":['
    '{"id":"scope","text":"范围？","dimension":"constraints","blocking":false,'
    '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
    '"recommend":"A"},'
    '{"id":"success","text":"验收？","dimension":"acceptance","blocking":false,'
    '"options":[{"key":"C","text":"丙"},{"key":"D","text":"丁"}],'
    '"recommend":"C"}'
    "]}\n```")


async def test_clarification_metrics_exposed_with_known_fixture(client, seeded):
    tid = await _create_task(client, "T-METRICS")
    await _dispatch(client, tid)

    # 先存一份完整简报：此时没有轮次，差异保持未归属。
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})).status_code == 200
    await _post_cindy_questions(client, tid, _DIMENSION_QUESTIONS)
    answered = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "回答",
              "answers": [
                  {"question_id": "scope", "option": "A"},    # 采纳推荐
                  {"question_id": "success", "option": "D"},  # 未采纳推荐
              ]})
    assert answered.status_code == 200, answered.text
    # 本轮只动 assumptions/risks；字段级差异挂到第 1 轮。
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(
            assumptions=["已有用户表", "支持 SSO"], risks=[])})).status_code == 200
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirmed.status_code == 200, confirmed.text

    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    metrics = ledger["metrics"]
    assert metrics["rounds"] == 1
    assert metrics["questions_by_dimension"]["constraints"] == 1
    assert metrics["questions_by_dimension"]["acceptance"] == 1
    assert metrics["answered"] == 2
    assert metrics["unanswered"] == 0
    assert metrics["recommended"] == {
        "questions": 2,
        "answered": 2,
        "accepted": 1,
        "declined": 1,
        "acceptance_rate": 0.5,
    }
    assert metrics["brief_changes_by_round"] == [
        {"round": 1, "fields": ["assumptions", "risks"], "count": 2}]
    assert metrics["assumptions_at_confirmation"] == 2
    assert metrics["risks_at_confirmation"] == 0
    # 只暴露可解释计数，不引入总分/排行榜。
    assert "score" not in metrics
    assert "leaderboard" not in ledger
    # 轻量汇总同样带指标，前端不必另算。
    assert ledger["summary"]["metrics"]["rounds"] == 1
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["ledger"]["metrics"]["answered"] == 2


async def test_clarification_metrics_are_task_scoped_for_readers(
        client, seeded, app):
    tid_a = await _create_task(client, "T-METRICS-A")
    await _dispatch(client, tid_a)
    tid_b = await _create_task(client, "T-METRICS-B")
    await _dispatch(client, tid_b)
    await _post_cindy_questions(client, tid_a, _DIMENSION_QUESTIONS)

    ledger_a = (await client.get(
        f"{API}/tasks/{tid_a}/clarification/ledger",
        headers=human_headers())).json()
    ledger_b = (await client.get(
        f"{API}/tasks/{tid_b}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger_a["metrics"]["questions_by_dimension"]["constraints"] == 1
    assert ledger_b["metrics"]["rounds"] == 0
    assert ledger_b["metrics"]["questions_by_dimension"]["constraints"] == 0

    # 与澄清记录相同的权限：非参与者角色既不能读记录，也拿不到指标。
    bound = _agent_session(app, "cindy", tid_a)
    denied = await client.get(
        f"{API}/tasks/{tid_b}/clarification/ledger", headers=bound)
    assert denied.status_code == 403, denied.text


# ---- #459: BriefSession projection, human accept and atomic confirm --------


async def test_clarification_state_exposes_brief_session_projection(
        client, seeded):
    tid = await _create_task(client, "T-PROJ")
    await _dispatch(client, tid)
    draft = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(open_questions=[
            "[阻塞] 证据不足时是否算完成？", "[已接受] 旧浏览器不覆盖",
            "legacy 未标记"])})
    assert draft.status_code == 200, draft.text
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["version"] == state["brief_version"] == 1
    assert state["content"]["goal"] == "实现登录"
    assert "open_questions" not in state["content"]
    assert [q["text"] for q in state["questions"]["blocking"]] == [
        "证据不足时是否算完成？"]
    assert [q["text"] for q in state["questions"]["open"]] == [
        "旧浏览器不覆盖", "legacy 未标记"]
    assert state["questions"]["accepted"] == []
    assert all(q["decided_by"] is None for q in state["questions"]["open"])
    assert state["gate"]["can_confirm"] is False
    assert [r["code"] for r in state["gate"]["reasons"]] == [
        "blocking_questions", "unaccepted_questions"]
    assert state["status_label"] == "澄清中"
    assert state["action_hint"]["kind"] == "resolve_blocking"


async def test_accept_questions_endpoint_persists_and_survives_refresh(
        client, seeded):
    tid = await _create_task(client, "T-ACCEPT")
    await _dispatch(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(open_questions=["是否支持 SSO"])})
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    qid = state["questions"]["open"][0]["id"]

    # Non-human actors cannot accept.
    denied = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=auth_headers("developer"),
        json={"question_ids": [qid]})
    assert denied.status_code in (401, 403)

    accepted = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=human_headers(), json={"question_ids": [qid]})
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["gate"]["can_confirm"] is True
    assert body["gate"]["reasons"] == []
    accepted_q = body["questions"]["accepted"][0]
    assert accepted_q["id"] == qid
    assert accepted_q["decided_by"] == "human"
    assert accepted_q["decided_at"]

    # Refresh/GET returns the same persisted decision and no re-armed gate.
    refreshed = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert refreshed["gate"] == body["gate"]
    assert refreshed["questions"]["accepted"][0]["id"] == qid
    assert refreshed["questions"]["open"] == []


async def test_confirm_atomically_accepts_open_questions_via_api(
        client, seeded):
    tid = await _create_task(client, "T-ATOMIC")
    await _dispatch(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(open_questions=[
            "[已接受] 旧浏览器不覆盖", "legacy 未标记"])})
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert len(state["questions"]["open"]) == 2
    assert state["questions"]["accepted"] == []

    rejected = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={})
    assert rejected.status_code == 422, rejected.text
    unchanged = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert unchanged["status"] == "in_progress"
    assert unchanged["version"] == state["version"]
    assert len(unchanged["questions"]["open"]) == 2
    assert unchanged["questions"]["accepted"] == []

    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()["clarification"]
    assert result["status"] == "confirmed"
    assert [q["status"] for q in result["questions"]["accepted"]] == [
        "accepted", "accepted"]
    assert all(q["decided_by"] == "human"
               for q in result["questions"]["accepted"])
    assert result["brief"]["open_questions"] == [
        "旧浏览器不覆盖", "legacy 未标记"]
    assert result["brief"]["question_decisions"]
    assert result["gate"]["can_confirm"] is False

    refreshed = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert [q["id"] for q in refreshed["questions"]["accepted"]] == [
        q["id"] for q in result["questions"]["accepted"]]


async def test_confirm_rejects_stale_expected_version_without_writes(
        client, seeded):
    tid = await _create_task(client, "T-CONCURRENT")
    await _dispatch(client, tid)
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    stale = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"expected_version": state["version"] - 1, "accept_open": True})
    assert stale.status_code == 409, stale.text
    unchanged = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert unchanged["status"] == "in_progress"
    assert unchanged["version"] == state["version"]


# ---- #461: structured question metadata, resolve command and context --------

_BLOCKING_QUESTION = (
    "```anvil-questions\n"
    '{"questions":[{"id":"gap","text":"证据不足时算完成吗？",'
    '"dimension":"acceptance","blocking":true,'
    '"options":[{"key":"A","text":"算"},{"key":"B","text":"不算"}],'
    '"recommend":"B","why":"验收需要可观察证据"}]}\n```')


async def test_question_block_without_lifecycle_metadata_is_rejected_api(
        client, seeded):
    tid = await _create_task(client, "T-461-BAD")
    await _dispatch(client, tid)
    missing = (
        "```anvil-questions\n"
        '{"questions":[{"id":"q1","text":"问题？",'
        '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
        '"recommend":"A"}]}\n```')
    await _post_cindy_questions(client, tid, missing)

    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert state["round"] == 0
    assert state["ledger"]["rounds"] == 0
    assert state["questions"]["blocking"] == []
    assert state["questions"]["open"] == []
    ledger = (await client.get(
        f"{API}/tasks/{tid}/clarification/ledger",
        headers=human_headers())).json()
    assert ledger["rounds"] == []
    # Visible diagnostic reminder exists in the timeline.
    timeline = await client.get(
        f"{API}/tasks/{tid}/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    assert "问题块" in timeline.text and "未计入澄清轮次" in timeline.text
    items = timeline.json()["items"]
    mention_row = next(
        item for item in items
        if item.get("kind") == "mention" and item.get("role") == "cindy")
    diagnostic = (mention_row.get("payload") or {}).get("invalid_question") or ""
    assert "dimension" in diagnostic


async def test_resolve_question_endpoint_requires_evidence_and_records_audit(
        client, seeded):
    tid = await _create_task(client, "T-461-RESOLVE")
    await _dispatch(client, tid)
    await _post_cindy_questions(client, tid, _BLOCKING_QUESTION)
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert [q["id"] for q in state["questions"]["blocking"]] == ["gap"]
    assert state["questions"]["blocking"][0]["dimension"] == "acceptance"
    assert state["questions"]["blocking"][0]["blocking"] is True

    # Non-planner agent cannot resolve.
    forbidden = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/resolve",
        headers=auth_headers("developer"),
        json={"question_id": "gap", "folded_into": "acceptance"})
    assert forbidden.status_code in (401, 403), forbidden.text

    # Missing/invalid folded_into is rejected.
    invalid = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/resolve",
        headers=auth_headers("cindy"),
        json={"question_id": "gap", "folded_into": "open_questions"})
    assert invalid.status_code == 422, invalid.text

    # Cindy cannot close an unanswered blocking question on her own.
    blocked = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/resolve",
        headers=auth_headers("cindy"),
        json={"question_id": "gap", "folded_into": "acceptance"})
    assert blocked.status_code == 409, blocked.text
    still = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert [q["id"] for q in still["questions"]["blocking"]] == ["gap"]

    # Human answers: Cindy can now resolve by id with a fold target.
    answer = await client.post(
        f"{API}/tasks/{tid}/mention", headers=human_headers(),
        json={"target": "cindy", "message": "回答：B",
              "answers": [{"question_id": "gap", "option": "B"}]})
    assert answer.status_code == 200, answer.text
    resolved = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/resolve",
        headers=auth_headers("cindy"),
        json={"question_id": "gap", "folded_into": "acceptance",
              "reason": "写入验收口径"})
    assert resolved.status_code == 200, resolved.text
    body = resolved.json()
    assert body["questions"]["blocking"] == []
    assert body["questions"]["open"] == []
    record = body["questions"]["resolved"][0]
    assert record["id"] == "gap"
    assert record["status"] == "resolved"
    assert record["decided_by"] == "cindy"
    assert record["folded_into"] == "acceptance"
    assert any(e.get("kind") == "human_answer" and e.get("answer") == "B"
               for e in record["evidence"])
    assert body["gate"]["can_confirm"] is False
    assert "brief_missing_fields" in [
        reason["code"] for reason in body["gate"]["reasons"]]

    # Resolved questions leave the pending list and survive refresh; the
    # snapshot keeps the audit evidence for planner/auditor reads.
    assert (await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(acceptance=["登录成功返回 token", "证据不足写无法判断"])}
    )).status_code == 200
    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True})
    assert confirmed.status_code == 200, confirmed.text
    decisions = confirmed.json()["clarification"]["brief"]["question_decisions"]
    assert decisions and decisions[0]["id"] == "gap"
    assert decisions[0]["status"] == "resolved"
    assert decisions[0]["folded_into"] == "acceptance"
    assert decisions[0]["evidence"]


async def test_human_edit_evidence_allows_cindy_resolve_via_api(client, seeded):
    tid = await _create_task(client, "T-461-EDIT")
    await _dispatch(client, tid)
    await _post_cindy_questions(client, tid, _BLOCKING_QUESTION)
    state = (await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())).json()
    assert [q["id"] for q in state["questions"]["blocking"]] == ["gap"]
    human_draft = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief(acceptance=["登录成功返回 token", "写明无法判断"])})
    assert human_draft.status_code == 200, human_draft.text
    resolved = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/resolve",
        headers=auth_headers("cindy"),
        json={"question_id": "gap",
              "folded_into": {"field": "acceptance", "index": 1}})
    assert resolved.status_code == 200, resolved.text
    record = resolved.json()["questions"]["resolved"][0]
    assert any(e.get("kind") == "human_edit" for e in record["evidence"])
    assert record["folded_into"] == {"field": "acceptance", "index": 1}
