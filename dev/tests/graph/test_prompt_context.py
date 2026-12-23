"""@ 反馈进入步骤/回复上下文：步骤 run 注入最近会话；回复 run 用 REPLY_PROTOCOL。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import memory
from anvil.util import now_iso

pytest.importorskip("anvil.graph")
from anvil.graph import nodes, render  # noqa: E402
from anvil.services import runs as runs_service  # noqa: E402
from anvil.services import tasks as tasks_service  # noqa: E402


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "p.db"))
    now = now_iso()
    c.execute("INSERT INTO tasks (id,title,description,status,repo,created_at,updated_at) "
              "VALUES ('T1','跳棋','实现跳棋','in_progress','openssl',?,?)", (now, now))
    c.commit()
    yield c
    c.close()


def test_step_prompt_includes_recent_mentions(conn):
    tasks_service.mention(conn, "T1", "designer", "developer", "接口字段少了 moveId，请确认")
    tasks_service.mention(conn, "T1", "developer", "designer", "已补上，见 v2 接口文档")
    run = runs_service.create_run(conn, "developer", "T1",
                                  prompt="## 工作流步骤 S3：实现引擎",
                                  step_id="S3", workflow_id="wf-1")
    task = {"title": "跳棋", "description": "实现跳棋"}
    prompt = nodes._prompt_for_run(conn, run, task)
    assert "接口字段少了 moveId" in prompt          # 未读反馈进入上下文
    assert "## 未读会话" in prompt
    assert "anvil inbox check" in prompt            # 拉模式指针
    assert "交叉确认" in prompt                     # 挑战式协作协议
    assert "anvil step submit" in prompt


def test_reply_prompt_uses_reply_protocol(conn):
    run = runs_service.create_run(
        conn, "developer", "T1",
        prompt="[anvil:reply]你在任务会话中被 pm @：\n验收口径有歧义，请确认")
    prompt = nodes._prompt_for_run(conn, run, {"title": "跳棋", "description": "实现跳棋"})
    assert "验收口径有歧义" in prompt
    assert "只做讨论" in prompt
    assert "不要 claim 或 submit **当前任务**" in prompt
    assert "另一个任务或子任务" in prompt             # 允许按消息指示 claim 子任务
    assert "anvil step submit" not in prompt


def test_protocols_include_attachment_budget():
    """角色协议必须要求自律：不携带大文件/大图，优先片段读取与路径引用。"""
    assert "附件预算" in render.PROTOCOL
    assert "附件预算" in render.STEP_PROTOCOL
    assert "offset+limit" in render.STEP_PROTOCOL
    assert "不要反复读取" in render.STEP_PROTOCOL


def test_protocols_require_deliverable_manifest():
    """提交 human 评审前必须给出交付件清单：性质、内容简介、绝对路径。"""
    for protocol in (render.PROTOCOL, render.STEP_PROTOCOL, render.FINDING_PROTOCOL,
                     render.REPLY_PROTOCOL):
        assert "交付件清单" in protocol
        assert "性质" in protocol
        assert "内容简介" in protocol
        assert "绝对路径" in protocol
        assert "无具体交付件" in protocol
    assert "test -f" in render.PROTOCOL
    assert "test -f" in render.STEP_PROTOCOL


def test_protocols_require_human_readable_messages():
    """所有可能直面人类的 run 都要注入「面向自然人」的沟通规范。"""
    for protocol in (render.PROTOCOL, render.STEP_PROTOCOL, render.REPLY_PROTOCOL,
                     render.FINDING_PROTOCOL, render.PLANNING_PROTOCOL):
        assert render.HUMAN_COMMUNICATION_PROTOCOL in protocol
    composed = render.STEP_PROTOCOL + "\n\n" + render.STEP_FINDING_PROTOCOL
    assert composed.count(render.HUMAN_COMMUNICATION_PROTOCOL) == 1
    for needle in ("面向自然人的沟通", "第一段先写结论", "平实中文", "自包含",
                   "选项、各自后果、你的推荐", "批准/驳回后下一步",
                   "性质/内容简介/绝对路径", "一条整合后的消息", "反例",
                   "公开评论和角色间交接", "【技术细节】", "【/技术细节】"):
        assert needle in render.HUMAN_COMMUNICATION_PROTOCOL


def test_protocol_blocks_do_not_double_blank_lines():
    """协议块拼接：块自带尾部换行，分隔符不应再叠加出多余空行。

    回归：以前用 ``block + "\\n\\n" + next`` 会产生 ``\\n\\n\\n``，在提示词里多出
    一整行空白；统一改为单个换行分隔。
    """
    for protocol in (render.PROTOCOL, render.STEP_PROTOCOL,
                     render.REPLY_PROTOCOL, render.FINDING_PROTOCOL,
                     render.PLANNING_PROTOCOL):
        assert "\n\n\n" not in protocol


def test_human_protocol_documents_slice_decision_flag():
    """角色必须知道用 ``--decision`` 在 slice 上请求人工决策。"""
    assert "--decision" in render.HUMAN_COMMUNICATION_PROTOCOL
    assert "anvil-questions" in render.HUMAN_COMMUNICATION_PROTOCOL
    assert "--decision" in render.STEP_PROTOCOL


def test_await_review_notifies_human_with_task_title(tmp_path, monkeypatch):
    """普通任务提交进入评审时，@human 通知要带任务名和明确的评审动作。"""
    db_path = str(tmp_path / "g.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','跳棋','实现跳棋','in_progress',?,?)", (now, now))
    conn.commit()
    run = runs_service.create_run(conn, "developer", "T1", prompt="执行任务")
    runs_service.set_status(conn, run["id"], "submitted")
    conn.close()

    monkeypatch.setattr(nodes, "interrupt", lambda payload: {})
    nodes.await_review_node(
        {}, {"configurable": {"thread_id": run["id"], "db_path": db_path}})

    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM activities WHERE task_id='T1' AND kind='mention' "
            "ORDER BY id DESC LIMIT 1").fetchone()
        assert row is not None
        payload = json.loads(row["payload_json"])
        message = payload["message"]
        assert "跳棋" in message
        assert "交付件清单" in message
        assert "通过或驳回" in message
        # E4a: submitted-for-review is a parked notification, not a todo.
        assert payload["reply_required"] is False
        assert payload["park_run"] is True
        assert "context" not in payload
    finally:
        conn.close()


def test_protocols_define_delegation_contract():
    """子任务 = 委派工单：默认不建、六类触发、父 step、验收与排队语义。"""
    for protocol in (render.PROTOCOL, render.STEP_PROTOCOL):
        assert "委派工单" in protocol
        assert "默认不建" in protocol
        assert "--parent-step" in protocol
        assert "目标" in protocol and "验收" in protocol
        assert "scope" in protocol and "TTL" in protocol
        assert "排队" in protocol
        assert "delegation-accept" in protocol
        assert "delegation-reject" in protocol
    assert "subagent_hint" in render.STEP_PROTOCOL
    assert "summary/evidence" in render.STEP_PROTOCOL
    assert "委派" in render.REPLY_PROTOCOL
    assert "--parent-step" in render.REPLY_PROTOCOL


def test_step_prompt_uses_agent_inbox_and_stays_small(conn):
    for i in range(60):
        tasks_service.comment(conn, "T1", "pm", f"{i}:" + "长内容" * 100)
    run = runs_service.create_run(conn, "developer", "T1",
                                  prompt="## 工作流步骤 S3：实现", step_id="S3",
                                  workflow_id="wf-1")
    prompt = nodes._prompt_for_run(conn, run, {"title": "跳棋", "description": "实现"})
    assert "## 未读会话" in prompt and "anvil inbox check" in prompt
    # 不把全量历史 push 进上下文（含协作/委派/派遣与人类沟通协议头）。
    # v1.80.1 在人类沟通协议中加入 grill 选项/文字答复规则，基线相应上调。
    # v1.87.1 决策协议补充「本步骤证据过期/上游免 TTL/补交证据」文案。
    # v1.88.0 #479 增加执行期自治/角色协商与 L1 边界规则，基线相应上调。
    # v1.88.1 人类沟通协议加入禁止占位消息规则，基线相应上调。
    assert len(prompt) < 11400


def test_projected_protocol_matches_run_kind(conn):
    planner = runs_service.create_run(conn, "cindy", "T1", prompt="[anvil:plan]\n请规划")
    assert nodes._protocol_for_run(conn, planner) == (
        render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL)

    step = runs_service.create_run(conn, "developer", "T1", prompt="步骤说明",
                                   step_id="S1", workflow_id="wf-1")
    assert nodes._protocol_for_run(conn, step) == render.STEP_PROTOCOL

    normal = runs_service.create_run(conn, "developer", "T1", prompt="普通任务")
    assert nodes._protocol_for_run(conn, normal) == render.PROTOCOL


def test_finding_run_uses_finding_protocol(conn):
    """[anvil:findings] run 注入问题板协议，不能退化成只讨论的 REPLY_PROTOCOL。"""
    run = runs_service.create_run(
        conn, "auditor", "T1",
        prompt="[anvil:findings]问题板需要复核：请补 PoC")
    prompt = nodes._prompt_for_run(conn, run, {"title": "审计", "description": "安全审计"})
    assert "问题板需要复核" in prompt
    assert "anvil finding add" in prompt
    assert "anvil finding complete" in prompt
    assert "只做讨论" not in prompt
    assert nodes._protocol_for_run(conn, run) == render.FINDING_PROTOCOL


def test_reviewer_step_gets_finding_protocol(conn):
    """启用问题板且执行者是 reviewer 时，步骤 run 同时注入填写协议。"""
    now = now_iso()
    conn.execute("UPDATE tasks SET issue_board_enabled=1 WHERE id='T1'")
    conn.execute(
        "INSERT INTO task_reviewers (task_id, role_slug, source, added_at) VALUES (?,?,?,?)",
        ("T1", "auditor", "human", now))
    conn.commit()
    reviewer = runs_service.create_run(conn, "auditor", "T1", prompt="步骤说明",
                                       step_id="S1", workflow_id="wf-1")
    developer = runs_service.create_run(conn, "developer", "T1", prompt="步骤说明",
                                        step_id="S2", workflow_id="wf-1")
    reviewer_prompt = nodes._prompt_for_run(
        conn, reviewer, tasks_service.get(conn, "T1"))
    assert "anvil finding add" in reviewer_prompt
    assert "不要执行 `anvil finding complete`" in reviewer_prompt
    assert "anvil finding add" not in nodes._prompt_for_run(
        conn, developer, tasks_service.get(conn, "T1"))
    assert nodes._protocol_for_run(conn, reviewer) == (
        render.STEP_PROTOCOL + "\n\n" + render.STEP_FINDING_PROTOCOL)


def test_step_prompt_includes_knowledge_hint(conn, tmp_path, monkeypatch):
    """warm session 的步骤 prompt 也要有知识库入口与相关标题。"""
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    conn.execute("UPDATE tasks SET tags_json='[\"jwt\"]' WHERE id='T1'")
    conn.commit()
    memory.write_note(
        conn, "developer", "vulns/jwt.md",
        "JWT algorithm confusion pattern", kind="vulnerability_pattern",
        scope="role", tags=["jwt"], repo="openssl")

    run = runs_service.create_run(conn, "developer", "T1",
                                  prompt="## 工作流步骤 S3：实现 JWT 校验",
                                  step_id="S3", workflow_id="wf-1")
    prompt = nodes._prompt_for_run(conn, run, {"title": "跳棋", "description": "实现跳棋"})
    assert "## 可用知识（按需检索）" in prompt
    assert "漏洞模式 1" in prompt
    assert "JWT algorithm confusion" in prompt
    assert "anvil knowledge search" in prompt
    # 交付件显式登记要求并入共享 manifest（#109），步骤 prompt 基线随之 +62 字符。
    # v1.87.1 决策协议补充证据 TTL 文案，基线相应上调。
    # v1.88.0 #479 增加执行期自治/角色协商与 L1 边界规则，基线相应上调。
    # v1.88.1 人类沟通协议加入禁止占位消息规则，基线相应上调。
    assert len(prompt) < 10500


def test_non_step_prompt_uses_compact_knowledge_hint(conn, tmp_path, monkeypatch):
    """普通/回复/规划 run 只给一行知识入口，避免与 CIC 的完整检索块重复。"""
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    memory.write_note(
        conn, "developer", "vulns/jwt.md", "JWT compact hint pattern",
        kind="vulnerability_pattern", scope="role", tags=["jwt"])

    run = runs_service.create_run(conn, "developer", "T1", prompt="普通任务")
    prompt = nodes._prompt_for_run(conn, run, {"title": "跳棋", "description": "实现跳棋"})
    assert "知识库：" in prompt
    assert "## 可用知识" not in prompt
    hint_line = next(line for line in prompt.splitlines() if line.startswith("知识库："))
    assert len(hint_line) <= 320
    assert "anvil knowledge search" in hint_line


def test_context_for_task_excludes_snapshot_and_other_tasks(conn, tmp_path, monkeypatch):
    """投影只带可复用知识：任务快照/其它任务内容不进入 CLAUDE.md。"""
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    memory.write_note(
        conn, "developer", "knowledge/T1/snap.md", "SNAPSHOTONLYUNIQUE jwt",
        kind="task_snapshot", scope="task", task_id="T1")
    memory.write_note(
        conn, "developer", "vulns/jwt.md", "ROLEONLYUNIQUE jwt pattern",
        kind="vulnerability_pattern", scope="role", tags=["jwt"])

    ctx = memory.context_for_task(
        conn, "developer", {"id": "T1", "title": "跳棋", "tags": ["jwt"], "repo": None})
    assert ctx["snapshot"] == ""
    assert ctx["notes"]
    joined = "\n".join(ctx["notes"])
    assert "ROLEONLYUNIQUE" in joined
    assert "SNAPSHOTONLYUNIQUE" not in joined
    assert len(joined) <= 4000


def test_workspace_projection_is_contract_only(tmp_path, monkeypatch):
    """工作区 CLAUDE.md 只写稳定角色/任务契约，不写阶段协议。

    反向断言：投影文件不得包含任何阶段协议文本（此处以步骤协议为例）。
    """
    from anvil.services import task_workspace

    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")

    db = str(tmp_path / "projection.db")
    conn = connect(db)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','跳棋','实现跳棋','in_progress',?,?)", (now, now))
    conn.commit()
    run = runs_service.create_run(
        conn, "dev", "T1", prompt="## 工作流步骤 S3：实现",
        step_id="S3", workflow_id="wf-1")
    ws = task_workspace.resolve(conn, "T1")
    conn.close()
    assert ws

    assert nodes.project_run_by_path(db, run["id"]) is True
    text = (Path(ws) / "CLAUDE.md").read_text(encoding="utf-8")

    # 稳定契约（任务身份 + managed block）仍在
    assert "<!-- ANVIL:BEGIN -->" in text
    assert "跳棋" in text and "实现跳棋" in text
    # 反向断言：投影不含步骤阶段协议
    assert render.STEP_PROTOCOL not in text
    assert "anvil step submit" not in text
    assert "## 完成方式" not in text
    assert "## 协议" not in text


def test_project_instruction_uses_given_protocol(tmp_path):
    target = tmp_path / "CLAUDE.md"
    render.project_instruction(target, "", {"title": "t"}, protocol=render.STEP_PROTOCOL)
    text = target.read_text(encoding="utf-8")
    assert "anvil step submit" in text
    assert "第一步必须执行 `anvil task claim" not in text


def test_step_continuation_header_reports_delegation_wait(conn):
    """续跑头必须显式告诉父 step：在等谁、该验收还是继续等待。"""
    from anvil.services import workflow as workflow_service

    wf = workflow_service.create_workflow(conn, "T1", {
        "steps": [{"id": "S1", "title": "执行", "role": "developer"}]})
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,type,parent_id,parent_step_id,"
        "parent_workflow_id,parent_execution_no,created_at,updated_at) "
        "VALUES ('C1','构造 PoC','in_progress','delegation','T1','S1',?,1,?,?)",
        (wf["id"], now, now))
    run = runs_service.create_run(
        conn, "developer", "T1", prompt="步骤说明", step_id="S1",
        workflow_id=wf["id"])
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id=? "
        "WHERE workflow_id=? AND step_id='S1'", (run["id"], wf["id"]))
    conn.commit()

    prompt = nodes._prompt_for_run(
        conn, {**run, "wake_note": "step-nudge S1 #1"},
        tasks_service.get(conn, "T1"))
    assert "等待中的委派" in prompt
    assert "C1" in prompt
    assert "不要重复创建同一委派" in prompt

    conn.execute("UPDATE tasks SET status='in_review' WHERE id='C1'")
    conn.commit()
    prompt = nodes._prompt_for_run(
        conn, {**run, "wake_note": "wake-request"}, tasks_service.get(conn, "T1"))
    assert "待验收的委派" in prompt
    assert "delegation-accept" in prompt


def test_prompt_for_run_by_path_renders_latest_wake_note(tmp_path):
    """daemon 写 stdin 前重算提示词：排队期间追加的 wake_note 必须可见。"""
    from anvil.db import connect
    from anvil.services import dispatch as dispatch_service

    db_path = str(tmp_path / "render.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
                 "VALUES ('T1','跳棋','实现跳棋','in_progress',?,?)", (now, now))
    conn.commit()
    run = runs_service.create_run(conn, "developer", "T1", prompt="步骤说明",
                                  step_id="S1", workflow_id="wf-1")
    dispatch_service.append_wake_note(
        conn, run["id"], "[委派待验收] 子任务 C1 已提交，请验收")
    conn.commit()
    conn.close()

    text = nodes.prompt_for_run_by_path(db_path, run["id"])
    assert text is not None
    assert "委派待验收" in text


def test_collaboration_protocol_defines_modes_and_q1_branches():
    """SDD：四种协作方式与 workflow 已排定分支必须完整写给 LLM。"""
    from anvil.graph import render

    text = render.COLLABORATION_PROTOCOL
    for needle in (
        "协作方式选择", "先查 workflow", "已执行", "执行中", "尚未启动",
        "没有该 slice 的 run/上下文", "mention", "subagent", "委派", "派遣", "cindy",
        "blocking", "anvil task note", "不要唤醒", "同角色", "独立产出并被验收",
    ):
        assert needle in text, needle
    # 旧绝对句必须消失，避免 mention 永远挤掉委派。
    assert "能用当前 step 或 `anvil task mention` 解决的，不建子任务" not in (
        render.DELEGATION_PROTOCOL)
    assert "能用当前 step 或 mention 解决的" not in render.DELEGATION_PROTOCOL
    # 委派禁止同角色自锁。
    assert "目标角色 ≠ 当前 step 角色" in render.DELEGATION_PROTOCOL
    # 派遣必须说清非阻塞/不等待/回切条件。
    for needle in ("非阻塞", "不阻塞本 step", "不要等待", "回切仅在原切片仍 running"):
        assert needle in render.DISPATCH_PROTOCOL, needle
    # STEP_PROTOCOL 组合顺序：协作判断在委派/派遣之前。
    step = render.STEP_PROTOCOL
    start = step.index(render.COLLABORATION_PROTOCOL)
    assert start < step.index(render.DELEGATION_PROTOCOL, start)
    assert step.index(render.DELEGATION_PROTOCOL, start) < step.index(
        render.DISPATCH_PROTOCOL, start)
