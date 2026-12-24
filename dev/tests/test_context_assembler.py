"""Context Packet：冷唤醒规划/澄清 run 的唯一输入包。

外部行为（公开接缝）：
- 规划/澄清冷唤醒只构造一个 ``WakePacket``，内含阶段协议、实时简报、
  Roster、知识、时间线、任务契约；
- 简报每次从 DB 实时读取，不依赖冻结在 run 里的旧副本；
- ``context_manifests`` 记录 ``kind=packet``、stage、区块与预算。
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.graph import render
from anvil.services import (
    context_assembler, ledger, memory, planning, roles as roles_service)
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.util import now_iso, jloads

pytest.importorskip("anvil.graph")


BRIEF = {
    "goal": "让审计员能快速定位 JWT 算法缺陷",
    "true_intent": "降低误报并给出可复现 PoC",
    "acceptance": ["覆盖 alg=none", "给出复现脚本"],
    "constraints": ["只读，不改生产代码"],
    "plan_shape": "loop",
    "weight": "standard",
}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    c = connect(str(tmp_path / "packet.db"))
    roles_service.create(c, slug="dev", display_name="Dev", definition={
        "runtime": {"id": "claude-code"},
        "capabilities": {"python": 0.9},
        "responsibilities": ["实现"],
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": ["repo-a"]},
    })
    yield c
    c.close()


def _task(conn, *, status="confirmed"):
    task = tasks_service.create(
        conn, title="JWT 审计", description="检查 JWT 实现", repo="openssl",
        tags=["jwt"], acceptance=["覆盖 alg=none", "给出复现脚本"],
        assignees=["dev"])
    conn.execute(
        "UPDATE tasks SET clarification_status=?, intent_brief_json=? WHERE id=?",
        (status, json.dumps(BRIEF, ensure_ascii=False), task["id"]))
    conn.commit()
    # 任务知识快照 + 会话时间线，用于验证知识与时间线各只出现一次。
    memory.write_note(
        conn, "dev", f"knowledge/{task['id']}/snapshot.md",
        "SNAPSHOTUNIQUE jwt strict 口径", kind="task_snapshot",
        scope="task", task_id=task["id"])
    tasks_service.comment(conn, task["id"], "pm", "TIMELINEUNIQUE 请先覆盖 alg=none")
    return tasks_service.get(conn, task["id"])


def test_planning_packet_contains_each_section_once(conn):
    task = _task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning")
    text = packet.render()

    # 阶段协议来自 T03 加载器
    assert packet.protocol == (
        render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL)
    assert render.PLANNING_PROTOCOL in text
    # 实时简报
    assert "已确认任务简报" in text and BRIEF["goal"] in text
    # Roster
    assert "## 参与角色（Roster）" in text and "dev" in text
    # 任务契约
    assert "## 任务契约" in text and task["id"] in text and "覆盖 alg=none" in text
    # 知识 / 时间线各只出现一次
    assert text.count("## 最近知识快照") == 1
    assert "SNAPSHOTUNIQUE" in text
    assert text.count("## 最近 25 条消息") == 1
    assert "TIMELINEUNIQUE" in text


def test_stable_projection_defers_volatile_knowledge_to_packet(conn, tmp_path):
    """#363：易变知识只进入 Context Packet，不写进 L0 指令文件。"""
    task = _task(conn)
    packet_text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning").render()
    assert "SNAPSHOTUNIQUE" in packet_text

    target = tmp_path / "CLAUDE.md"
    render.project_instruction(
        target, "# 角色指令", task, system_prompt="SYS",
        notes=["SNAPSHOTUNIQUE"], task_knowledge="SNAPSHOTUNIQUE",
        stable_only=True)
    text = target.read_text(encoding="utf-8")
    assert "SYS" in text
    assert "SNAPSHOTUNIQUE" not in text
    assert "## 任务" not in text


def test_brief_is_read_live_from_db(conn):
    task = _task(conn)
    first = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning").render()
    assert BRIEF["goal"] in first

    changed = dict(BRIEF)
    changed["goal"] = "LIVEGOAL 修改后的目标"
    conn.execute(
        "UPDATE tasks SET intent_brief_json=? WHERE id=?",
        (json.dumps(changed, ensure_ascii=False), task["id"]))
    conn.commit()

    second = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning").render()
    assert "LIVEGOAL 修改后的目标" in second
    assert BRIEF["goal"] not in second  # 旧简报不得残留


def test_packet_manifest_records_stage_sections_and_budget(conn):
    task = _task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning")
    packet_id = context_assembler.record_packet(conn, packet)
    assert packet_id is not None
    row = conn.execute(
        "SELECT * FROM context_manifests WHERE id=?", (packet_id,)).fetchone()
    assert row["kind"] == "packet"
    assert row["stage"] == "planning"
    assert row["budget_chars"] > 0
    assert row["total_chars"] > 0
    blocks = jloads(row["blocks_json"], [])
    names = {b["name"] for b in blocks}
    assert {"protocol", "brief", "roster", "knowledge", "timeline",
            "contract"} <= names


def test_clarify_packet_uses_draft_brief_and_protocol(conn):
    task = _task(conn, status="in_progress")
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="clarify")
    text = packet.render()
    assert packet.protocol == render.CLARIFY_PROTOCOL
    assert render.CLARIFY_PROTOCOL in text
    assert "当前简报草稿" in text and BRIEF["goal"] in text
    assert "## 参与角色（Roster）" in text
    assert "## 任务契约" in text


def test_clarify_packet_injects_remaining_questions_from_server_state(conn):
    from anvil.services import brief_session

    task = _task(conn, status="in_progress")
    brief_session.propose_questions(
        conn, task["id"],
        [
            {"id": "q-block", "text": "证据不足时算完成吗？",
             "dimension": "acceptance", "blocking": True,
             "options": [{"key": "A", "text": "算"}, {"key": "B", "text": "不算"}]},
            {"id": "q-open", "text": "旧浏览器是否覆盖？",
             "dimension": "non_goals", "blocking": False,
             "options": [{"key": "A", "text": "覆盖"}, {"key": "B", "text": "不覆盖"}]},
        ],
        actor="cindy")
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="clarify")
    text = packet.render()
    names = {section["name"] for section in packet.sections}
    assert "clarification_state" in names
    assert "当前澄清问题状态" in text
    assert "q-block" in text and "证据不足时算完成吗？" in text
    assert "dimension=acceptance" in text
    assert "q-open" in text and "旧浏览器是否覆盖？" in text
    assert "dimension=non_goals" in text
    assert "can_confirm=false" in text
    assert "阻塞" in text and "待接受" in text


def test_clarify_warm_state_includes_remaining_questions(conn):
    from anvil.services import brief_session

    task = _task(conn, status="in_progress")
    brief_session.propose_questions(
        conn, task["id"],
        [{"id": "q-block", "text": "阻塞问题", "dimension": "risks",
          "blocking": True,
          "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}]}],
        actor="cindy")
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="clarify",
        warm=True)
    text = packet.render()
    assert "q-block" in text and "阻塞问题" in text
    assert "can_confirm=false" in text


def _strict_in_progress_task(conn):
    task = _task(conn, status="in_progress")
    conn.execute(
        "UPDATE tasks SET intent_brief_json=? WHERE id=?",
        (json.dumps({**BRIEF, "weight": "strict"}, ensure_ascii=False),
         task["id"]))
    conn.commit()
    return task


def test_clarify_packet_injects_measurable_coverage_gaps(conn):
    from anvil.services import clarification_ledger

    task = _strict_in_progress_task(conn)
    clarification_ledger.record_round(
        conn, task["id"], run_id="coverage-round",
        questions=[{
            "id": "goal-q", "text": "目标？", "dimension": "goal",
            "blocking": False,
            "options": [{"key": "A", "text": "甲"},
                        {"key": "B", "text": "乙"}],
        }])
    clarification_ledger.record_answers(
        conn, task["id"], answers=[{"question_id": "goal-q", "option": "A"}])
    conn.commit()

    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="clarify")
    text = packet.render()
    assert "clarification_state" in {s["name"] for s in packet.sections}
    assert "澄清覆盖缺口" in text
    assert "尚未就结构化问题确认：约束（constraints）" in text
    assert "尚未就结构化问题确认：风险（risks）" in text
    assert "尚未就结构化问题确认：验收（acceptance）" in text
    assert "确认前必须补齐" in text


def test_clarify_packet_skips_gaps_for_unmeasurable_history(conn):
    task = _strict_in_progress_task(conn)
    stamp = now_iso()
    conn.execute(
        "INSERT INTO clarification_question_records "
        "(id,task_id,source,source_key,question_id,ordinal,text,raw_text,"
        " dimension,status,blocking,proposed_by,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy-old", task["id"], "legacy", "legacy:old", None, 1,
         "历史问题", "历史问题", None, "open", 0, "cindy", stamp, stamp))
    conn.commit()

    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="clarify")
    text = packet.render()
    assert "澄清覆盖缺口" not in text
    assert "尚未就结构化问题确认" not in text


def test_packet_stage_detection_prefers_stage_column_then_marker(conn):
    task = _task(conn)
    planned = runs_service.create_run(
        conn, "dev", task["id"], prompt="[anvil:plan]\n", stage="planning")
    assert context_assembler.packet_stage_for_run(conn, planned["id"]) == "planning"

    legacy = runs_service.create_run(
        conn, "dev", task["id"], prompt="[anvil:clarify]\n请澄清")
    assert context_assembler.packet_stage_for_run(conn, legacy["id"]) == "clarify"

    normal = runs_service.create_run(conn, "dev", task["id"], prompt="普通任务")
    assert context_assembler.packet_stage_for_run(conn, normal["id"]) is None


def test_duplicate_named_knowledge_blocks_are_deduplicated(conn, monkeypatch):
    """同一份知识块（按 name）在包内只出现一次。"""
    task = _task(conn)
    from anvil.services import context_engine

    real = context_engine.build_context_blocks

    def with_duplicate(conn_, role, task_id, *, slice_key=None, memo=None):
        blocks = list(real(conn_, role, task_id, slice_key=slice_key, memo=memo))
        blocks.append({
            "priority": 20, "order": 30, "cap": 4000, "min": 10,
            "text": "## 最近知识快照（自动整理）\nDUPKNOWLEDGE 重复快照",
            "name": "task_snapshot", "kind": "task_snapshot",
        })
        return blocks

    monkeypatch.setattr(context_engine, "build_context_blocks", with_duplicate)
    text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning").render()
    assert text.count("## 最近知识快照") == 1
    assert "SNAPSHOTUNIQUE" in text
    assert "DUPKNOWLEDGE" not in text


def test_packet_knowledge_and_timeline_share_one_budget(conn):
    """知识 + 时间线都从同一个包预算里取，不因分项下限而超出总预算。"""
    task = tasks_service.create(
        conn, title="预算任务", description="检查预算", repo="openssl",
        tags=["jwt"], acceptance=["覆盖 alg=none"], assignees=["dev"])
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(BRIEF, ensure_ascii=False), task["id"]))
    conn.commit()
    memory.write_note(
        conn, "dev", f"knowledge/{task['id']}/snapshot.md",
        "SNAPSHOTHEADUNIQUE\n" + ("快照" * 3000), kind="task_snapshot",
        scope="task", task_id=task["id"])
    for i in range(30):
        tasks_service.comment(conn, task["id"], "pm", f"MSG{i}:" + "长消息" * 150)

    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        budget_chars=500)
    assert packet.budget_chars == 500
    packed = sum(
        section["chars"] for section in packet.sections
        if section["name"] in ("knowledge", "timeline"))
    assert packed <= 500


def test_planning_and_clarify_prompts_drop_duplicate_timeline_transcript(conn):
    """时间线由上下文包（或 CIC）提供一次；run prompt 不再重复拼 transcript。"""
    from anvil.graph import nodes

    task = _task(conn)
    plan_run = runs_service.create_run(
        conn, "dev", task["id"], prompt="[anvil:plan]\n", stage="planning")
    plan_prompt = nodes._prompt_for_run(conn, plan_run, task)
    assert "TIMELINEUNIQUE" not in plan_prompt

    clarify_run = runs_service.create_run(
        conn, "dev", task["id"], prompt="[anvil:clarify]\n请澄清",
        origin="clarify", stage="clarify")
    clarify_prompt = nodes._prompt_for_run(conn, clarify_run, task)
    assert "TIMELINEUNIQUE" not in clarify_prompt

    text = context_assembler.build_wake_packet(
        conn, run_id=plan_run["id"], role="dev", task_id=task["id"],
        stage="planning").render()
    assert text.count("TIMELINEUNIQUE") == 1


def test_step_packet_scopes_timeline_and_knowledge_to_slice(conn):
    """步骤冷唤醒只取本切片的时间线与知识，并注入步骤协议而非规划协议。"""
    task = _task(conn)
    memory.write_note(
        conn, "dev", f"knowledge/{task['id']}/slice-a.md",
        "SLICEA-SNAPSHOT 本切片快照", kind="task_snapshot", scope="task",
        task_id=task["id"], slice_key="A")
    memory.write_note(
        conn, "dev", f"knowledge/{task['id']}/slice-b.md",
        "SLICEB-SNAPSHOT 其他切片快照", kind="task_snapshot", scope="task",
        task_id=task["id"], slice_key="B")
    tasks_service.comment(conn, task["id"], "pm", "SLICEA-MSG 本切片消息",
                          slice_key="A")
    tasks_service.comment(conn, task["id"], "pm", "SLICEB-MSG 其他切片消息",
                          slice_key="B")
    tasks_service.comment(conn, task["id"], "pm", "TASKWIDE-MSG 全任务消息")

    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        slice_key="A", prompt="## 工作流步骤 S1：实现\nSLICEA-STEP 步骤说明")
    text = packet.render()

    assert packet.protocol == render.STEP_PROTOCOL
    assert "SLICEA-STEP 步骤说明" in text
    assert "SLICEA-SNAPSHOT" in text
    assert "SLICEB-SNAPSHOT" not in text
    assert "SLICEA-MSG" in text and "TASKWIDE-MSG" in text
    assert "SLICEB-MSG" not in text
    assert "## 最近 25 条消息" in text
    assert "当前切片：A" in text
    # 步骤包不注入规划/澄清专属内容。
    assert render.PLANNING_PROTOCOL not in text
    assert "## 参与角色（Roster）" not in text
    assert "已确认任务简报" not in text


def test_reply_packet_uses_reply_protocol_without_planning(conn):
    """回复冷唤醒只带回复协议，绝不出现规划协议。"""
    task = _task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="reply",
        prompt="[anvil:reply]验收口径有歧义，请确认")
    text = packet.render()

    assert packet.protocol == render.REPLY_PROTOCOL
    assert render.REPLY_PROTOCOL in text
    assert render.PLANNING_PROTOCOL not in text
    assert render.REVISION_PROTOCOL not in text
    assert "[anvil:reply]" not in text
    assert "验收口径有歧义，请确认" in text


def test_step_and_reply_manifests_record_packet_stage(conn):
    """清单可区分 clarify/plan/step/reply：kind=packet 且 stage 原样落库。"""
    task = _task(conn)
    for stage in ("step", "reply"):
        packet = context_assembler.build_wake_packet(
            conn, run_id=None, role="dev", task_id=task["id"], stage=stage,
            slice_key="A")
        packet_id = context_assembler.record_packet(conn, packet)
        assert packet_id is not None
        row = conn.execute(
            "SELECT kind, stage, cycle_key FROM context_manifests WHERE id=?",
            (packet_id,)).fetchone()
        assert row["kind"] == "packet"
        assert row["stage"] == stage
        assert row["cycle_key"] == "A"


def test_packet_stage_detection_recognizes_step_and_reply(conn):
    task = _task(conn)
    step = runs_service.create_run(
        conn, "dev", task["id"], prompt="## 工作流步骤 S1：实现",
        step_id="S1", workflow_id="W1")
    assert context_assembler.packet_stage_for_run(conn, step["id"]) == "step"

    reply = runs_service.create_run(
        conn, "dev", task["id"], prompt="[anvil:reply]你在任务会话中被 @")
    assert context_assembler.packet_stage_for_run(conn, reply["id"]) == "reply"


def test_warm_packet_is_delta_only(conn):
    """warm 唤醒只给增量：wake note + 新未读 + 任务状态。

    不含阶段协议、简报全文、Roster、知识、时间线 transcript。
    """
    task = _task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        warm=True, wake_note="WAKENOTE 增量唤醒")
    text = packet.render()

    assert packet.warm is True
    assert packet.protocol == ""
    # 反向断言：没有任何阶段协议
    assert render.PLANNING_PROTOCOL not in text
    assert render.REVISION_PROTOCOL not in text
    # 不含简报全文 / Roster / 知识 / 完整时间线
    assert "已确认任务简报" not in text
    assert BRIEF["goal"] not in text
    assert BRIEF["true_intent"] not in text
    assert "## 参与角色（Roster）" not in text
    assert "SNAPSHOTUNIQUE" not in text
    assert "## 最近知识快照" not in text
    assert "## 最近 25 条消息" not in text
    # 只含增量区块
    assert "WAKENOTE 增量唤醒" in text
    assert "## 未读会话" in text
    names = {section["name"] for section in packet.sections}
    assert names <= {"wake_note", "unread", "task_state"}
    assert "task_state" in names


def test_cold_packet_dedupes_projection_l0_blocks(conn):
    """#373: L0 已由投影写入的原则/能力不再在冷包里重复注入。"""
    task = _task(conn)
    home = config.AGENTS_DIR / "dev"
    home.mkdir(parents=True, exist_ok=True)
    (home / "PRINCIPLES.md").write_text(
        "PRINCIPLEUNIQUE 始终先验证再提交。\n", encoding="utf-8")

    full = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning").render()
    assert "PRINCIPLEUNIQUE" in full
    assert "## 可用能力" in full

    deduped = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        dedupe_projection=True).render()
    assert "PRINCIPLEUNIQUE" not in deduped
    assert "## 可用能力" not in deduped
    # 契约/验收等冷唤醒必选内容仍然完整。
    assert "## 任务契约" in deduped
    assert "覆盖 alg=none" in deduped


def test_cold_reply_packet_trigger_message_appears_once(conn):
    """#373: reply 触发消息只在阶段输入出现，不在时间线再重复一次。"""
    task = _task(conn)
    tasks_service.comment(
        conn, task["id"], "pm", "TRIGGERUNIQUE 请确认验收口径")
    run = runs_service.create_run(
        conn, "dev", task["id"],
        prompt=("[anvil:reply]你在任务会话中被 pm @：\n"
                "TRIGGERUNIQUE 请确认验收口径\n\n请评估该反馈并回复你的判断与依据。"))
    text = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id=task["id"],
        stage="reply", dedupe_projection=True).render()
    assert text.count("TRIGGERUNIQUE 请确认验收口径") == 1
    # 触发消息仍作为回复阶段输入保留。
    assert "请评估该反馈并回复你的判断与依据" in text


def test_warm_generic_task_packet_is_delta_only(conn):
    """#373: 非阶段 task run 的热唤醒也只给增量，不再重发通用协议/任务正文/时间线。"""
    task = _task(conn)
    run = runs_service.create_run(
        conn, "dev", task["id"], prompt="GENERICTASK 普通任务正文")
    packet = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id=task["id"], stage="task",
        warm=True, wake_note="WAKENOTE 增量")
    text = packet.render()

    assert packet.warm is True
    assert packet.protocol == ""
    assert render.PROTOCOL not in text
    assert "GENERICTASK 普通任务正文" not in text
    assert "## 最近 25 条消息" not in text
    assert "WAKENOTE 增量" in text
    names = {section["name"] for section in packet.sections}
    assert names <= {"wake_note", "unread", "task_state"}


def test_warm_generic_findings_packet_is_delta_only(conn):
    """#373: findings run 的热唤醒同样不重发 findings 协议与正文。"""
    task = _task(conn)
    run = runs_service.create_run(
        conn, "dev", task["id"],
        prompt="[anvil:findings]FINDINGSTRIGGER 请复核问题板")
    packet = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id=task["id"],
        stage="findings", warm=True, wake_note="WAKENOTE 增量")
    text = packet.render()

    assert packet.protocol == ""
    assert render.FINDING_PROTOCOL not in text
    assert "FINDINGSTRIGGER 请复核问题板" not in text
    assert "WAKENOTE 增量" in text


def test_warm_packet_reports_workflow_state_without_body(conn):
    """warm 包给出当前 workflow 状态摘要，但不带简报正文。"""
    from anvil.services import workflow as workflow_service

    task = _task(conn)
    wf = workflow_service.create_workflow(
        conn, task["id"],
        {"steps": [{"id": "S1", "title": "实现 JWT 校验", "role": "dev"}]})
    text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        warm=True).render()

    assert "任务状态" in text
    assert str(wf["id"]) in text
    assert "S1" in text
    # 简报正文仍不进入 warm 包
    assert BRIEF["goal"] not in text
    assert "## 已确认任务简报" not in text


def test_cold_then_warm_switch_keeps_delta_context(conn):
    """cold → warm 切换：cold 给完整包，warm 仍保留新未读/状态/wake note。"""
    from anvil.services import workflow as workflow_service

    task = _task(conn)
    cold_text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning"
    ).render()
    assert render.PLANNING_PROTOCOL in cold_text
    assert "已确认任务简报" in cold_text
    assert "## 参与角色（Roster）" in cold_text

    workflow_service.create_workflow(
        conn, task["id"],
        {"steps": [{"id": "S1", "title": "实现", "role": "dev"}]})
    tasks_service.comment(conn, task["id"], "pm", "NEWUNREAD 新反馈")

    warm = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        warm=True, wake_note="回到任务")
    warm_text = warm.render()
    assert warm.protocol == ""
    assert render.PLANNING_PROTOCOL not in warm_text
    # 关键增量不丢
    assert "NEWUNREAD 新反馈" in warm_text
    assert "任务状态" in warm_text
    assert "回到任务" in warm_text


def test_start_planner_run_packet_uses_live_brief(conn, tmp_path):
    """start_planner_run 只冻结最小阶段输入；简报由装配器实时读取。"""
    task = _task(conn)
    run = planning.start_planner_run(
        conn, str(tmp_path / "plan.db"), None, task["id"], "dev",
        assignees=["dev"])
    assert "[anvil:plan]" in (run.get("prompt") or "")

    packet = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id=task["id"], stage="planning")
    text = packet.render()
    assert BRIEF["goal"] in text
    assert "## 参与角色（Roster）" in text

    changed = dict(BRIEF)
    changed["goal"] = "REPLANLIVE 新目标"
    conn.execute(
        "UPDATE tasks SET intent_brief_json=? WHERE id=?",
        (json.dumps(changed, ensure_ascii=False), task["id"]))
    conn.commit()
    again = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id=task["id"], stage="planning")
    assert "REPLANLIVE 新目标" in again.render()
    assert BRIEF["goal"] not in again.render()


def _heavy_task(conn):
    task = tasks_service.create(
        conn, title="重型预算任务", description="检查预算", repo="openssl",
        tags=["jwt"], acceptance=["覆盖 alg=none"], assignees=["dev"])
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(BRIEF, ensure_ascii=False), task["id"]))
    conn.commit()
    memory.write_note(
        conn, "dev", f"knowledge/{task['id']}/snapshot.md",
        "HEAVYBUDGET\n" + ("快照" * 4000), kind="task_snapshot",
        scope="task", task_id=task["id"])
    for i in range(40):
        tasks_service.comment(conn, task["id"], "pm", f"HEAVYMSG{i}:" + "长消息" * 150)
    return tasks_service.get(conn, task["id"])


def test_packet_budget_encompasses_all_sections(conn):
    """预算覆盖整个包：知识/时间线只拿固定区块之外的剩余额度，整包不超预算。"""
    task = _heavy_task(conn)
    # budget=1 时知识/时间线被全部让出，剩余正文即固定区块的 joined 长度。
    fixed_only = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        budget_chars=1)
    fixed_len = len(fixed_only.text)
    assert fixed_len > 0

    budget = fixed_len + 300
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        budget_chars=budget)
    # 含 stage/protocol/brief/roster/contract 的整包不超过预算。
    assert len(packet.text) <= budget
    assert packet.overrun_chars == 0


def test_packet_manifest_records_budget_overrun(conn):
    """固定区块本身就超过预算时，manifest 显式记录超预算字符数。"""
    task = _task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        budget_chars=100)
    assert packet.overrun_chars > 0
    assert packet.overrun_chars == max(0, len(packet.text) - packet.budget_chars)
    packet_id = context_assembler.record_packet(conn, packet)
    row = conn.execute(
        "SELECT * FROM context_manifests WHERE id=?", (packet_id,)).fetchone()
    assert row["overrun_chars"] == packet.overrun_chars


def test_packet_manifest_records_zero_overrun_when_fits(conn):
    task = _task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="planning",
        budget_chars=1_000_000)
    assert packet.overrun_chars == 0
    packet_id = context_assembler.record_packet(conn, packet)
    row = conn.execute(
        "SELECT * FROM context_manifests WHERE id=?", (packet_id,)).fetchone()
    assert row["overrun_chars"] == 0


def test_planning_packet_includes_cross_round_blocker_history(conn):
    task = _task(conn)
    tasks_service.mention(
        conn, task["id"], "cindy", "human",
        "B1 [阻塞] 证据不足时任务算完成吗？")
    tasks_service.mention(
        conn, task["id"], "human", "cindy", "B1 选 A：报告写明无法判断即可")
    tasks_service.mention(
        conn, task["id"], "cindy", "human",
        "B2 [阻塞] 补证责任属于谁？")
    tasks_service.mention(
        conn, task["id"], "human", "cindy", "B2 由发布团队补证")
    tasks_service.mention(
        conn, task["id"], "cindy", "human", "最新补充：只读审计")

    text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning").render()
    assert "规划阻塞处理历史" in text
    assert "B1 [阻塞]" in text and "B1 选 A" in text
    assert "B2 [阻塞]" in text and "B2 由发布团队补证" in text
    assert "最新补充：只读审计" in text
    assert "不得重复问已回答项" in text


def test_non_blocking_mention_does_not_load_blocker_history(conn):
    """提到“阻塞”但不是在报告阻塞（如“没有阻塞性问题”）不应触发历史块。"""
    task = _task(conn)
    tasks_service.mention(
        conn, task["id"], "cindy", "human",
        "目前没有阻塞性问题，按现有范围继续推进即可。")

    text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning").render()
    assert "规划阻塞处理历史" not in text


def test_blocker_id_next_to_cjk_triggers_history(conn):
    """CJK 会吞掉 \\b；紧贴中文的 B 编号也必须被识别（无 [阻塞] 标记）。"""
    task = _task(conn)
    tasks_service.mention(
        conn, task["id"], "cindy", "human", "关于B1的处理方式请先给出结论")

    text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"],
        stage="planning").render()
    assert "规划阻塞处理历史" in text
    assert "关于B1的处理方式请先给出结论" in text


def test_blocker_history_window_starts_at_latest_clarification(conn):
    """只回溯最近一次 clarification.started 之后的阻塞对话。"""
    task = _task(conn)
    tasks_service.mention(
        conn, task["id"], "cindy", "human", "B0 [阻塞] 澄清前的旧问题")
    old = conn.execute(
        "SELECT id FROM activities WHERE task_id=? ORDER BY id DESC LIMIT 1",
        (task["id"],)).fetchone()
    conn.execute(
        "UPDATE activities SET created_at='2000-01-01T00:00:00Z' WHERE id=?",
        (old["id"],))
    conn.commit()
    ledger.emit(
        conn, "clarification.started", task_id=task["id"],
        actor_type="human", actor="human", payload={})
    conn.commit()
    tasks_service.mention(
        conn, task["id"], "cindy", "human", "B1 [阻塞] 澄清后的新问题")

    history = context_assembler._planning_blocker_history(conn, task, task["id"])
    assert "B1 [阻塞] 澄清后的新问题" in history
    assert "B0 [阻塞] 澄清前的旧问题" not in history


def _recitation_task(conn):
    """带已完成/进行中/待开始步骤的任务，供进度便签测试复用。"""
    from anvil.services import workflow as workflow_service

    task = _task(conn)
    wf = workflow_service.create_workflow(conn, task["id"], {"steps": [
        {"id": "S1", "title": "梳理验收口径", "role": "dev"},
        {"id": "S2", "title": "实现 JWT 校验", "role": "dev"},
        {"id": "S3", "title": "回归验证", "role": "dev"},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved', summary='S1DONE 口径已确认' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.execute(
        "UPDATE workflow_steps SET status='running', summary='S2DOING 已写校验', "
        "feedback='S2BLOCK 等待证书', scope_paths_json='[\"src/jwt.py\"]', "
        "diff_stats_json='{\"src/jwt.py\": [10, 2]}' "
        "WHERE workflow_id=? AND step_id='S2'", (wf["id"],))
    conn.commit()
    return tasks_service.get(conn, task["id"]), wf


def test_cold_packet_injects_five_line_recitation_and_persists(conn, monkeypatch):
    """#377: 每次唤醒注入 5 行进度便签，并落盘为可由 notes 恢复的便签。"""
    monkeypatch.setattr(config, "RECITATION_ENABLED", True, raising=False)
    from anvil.services import recitation

    task, wf = _recitation_task(conn)
    run = runs_service.create_run(
        conn, "dev", task["id"], prompt="## 工作流步骤 S2：实现 JWT 校验",
        step_id="S2", workflow_id=wf["id"])
    packet = context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id=task["id"], stage="step",
        slice_key="S2", prompt="## 工作流步骤 S2：实现 JWT 校验")
    text = packet.render()

    for label in ("当前目标", "已完成", "下一步", "阻塞", "涉及文件"):
        assert text.count(f"- {label}：") == 1
    assert "S2" in text and "实现 JWT 校验" in text
    assert "S1DONE" in text
    assert "S2BLOCK" in text
    assert "src/jwt.py" in text
    # 便签落盘：不依赖 run/session 即可恢复。
    note = recitation.load(conn, "dev", task["id"], slice_key="S2")
    assert note is not None
    assert "当前目标：" in note["content"]


def test_warm_packet_injects_recitation_without_protocol_or_transcript(
        conn, monkeypatch):
    """#377: warm 增量末尾带五行便签，但不重发协议/知识/时间线。"""
    monkeypatch.setattr(config, "RECITATION_ENABLED", True, raising=False)

    task, _wf = _recitation_task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        warm=True, slice_key="S2", wake_note="WAKENOTE 增量")
    text = packet.render()

    for label in ("当前目标", "已完成", "下一步", "阻塞", "涉及文件"):
        assert text.count(f"- {label}：") == 1
    assert render.STEP_PROTOCOL not in text
    assert "## 最近 25 条消息" not in text
    assert "## 最近知识快照" not in text
    names = {section["name"] for section in packet.sections}
    assert "recitation" in names
    assert names <= {"wake_note", "unread", "task_state", "recitation"}
    assert packet.sections[-1]["name"] == "recitation"


def test_recitation_survives_run_and_session_reset(conn, monkeypatch):
    """#377: 轮换/换会话删除 run 后，便签仍能从 notes 恢复并再次注入。"""
    monkeypatch.setattr(config, "RECITATION_ENABLED", True, raising=False)
    from anvil.services import recitation

    task, wf = _recitation_task(conn)
    run = runs_service.create_run(
        conn, "dev", task["id"], prompt="## 工作流步骤 S2：实现 JWT 校验",
        step_id="S2", workflow_id=wf["id"])
    context_assembler.build_wake_packet(
        conn, run_id=run["id"], role="dev", task_id=task["id"], stage="step",
        slice_key="S2", prompt="## 工作流步骤 S2：实现 JWT 校验")

    # 模拟会话轮换：run 与其 native session 都不再存在。
    conn.execute("DELETE FROM runs WHERE id=?", (run["id"],))
    conn.commit()

    note = recitation.load(conn, "dev", task["id"], slice_key="S2")
    assert note is not None
    assert note["kind"] == "recitation"
    assert note["scope"] == "task"
    assert "当前目标：" in note["content"]
    # 文件也真实落盘在角色 notes 目录。
    files = list(config.AGENTS_DIR.rglob("recitation-S2.md"))
    assert files and "当前目标：" in files[0].read_text(encoding="utf-8")

    warm = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        warm=True, slice_key="S2")
    assert "当前目标：" in warm.render()


def test_recitation_flag_off_keeps_legacy_wake_layout(conn, monkeypatch):
    """#377: 关闭 flag 时冷/热唤醒布局与 v1.86 一致（可一键回滚）。"""
    monkeypatch.setattr(config, "RECITATION_ENABLED", False)

    task, _wf = _recitation_task(conn)
    cold = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        slice_key="S2", prompt="## 工作流步骤 S2：实现 JWT 校验")
    assert "进度便签" not in cold.render()

    warm = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        warm=True, slice_key="S2")
    assert "进度便签" not in warm.render()
    assert "recitation" not in {s["name"] for s in warm.sections}


def test_persisted_recitation_is_not_injected_as_related_knowledge(
        conn, monkeypatch):
    """#377: 便签只作为显式区块出现一次，不被知识检索当成相关记忆重复注入。"""
    monkeypatch.setattr(config, "RECITATION_ENABLED", True, raising=False)

    task, _wf = _recitation_task(conn)
    first = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        slice_key="S2", prompt="## 工作流步骤 S2：实现 JWT 校验").render()
    assert first.count("- 当前目标：") == 1

    # 第二次唤醒时便签已落盘；它不得再从 related_knowledge 进入一次。
    second = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        slice_key="S2", prompt="## 工作流步骤 S2：实现 JWT 校验").render()
    assert second.count("- 当前目标：") == 1


def test_recitation_stays_within_500_token_target(conn, monkeypatch):
    """#377: 文案再长，五行便签也保持在 ≤500 token（CJK 1 字≈1 token）。"""
    monkeypatch.setattr(config, "RECITATION_ENABLED", True, raising=False)
    from anvil.services import memory_tiers, recitation

    task, wf = _recitation_task(conn)
    long_text = "很长的进度描述" * 300
    conn.execute(
        "UPDATE workflow_steps SET title=?||step_id, summary=?, feedback=?, "
        "instructions=?, scope_paths_json=? WHERE workflow_id=?",
        (long_text, long_text, long_text, long_text,
         json.dumps([f"src/very/long/path/{i}.py" for i in range(50)]),
         wf["id"]))
    conn.commit()

    note = recitation.build(
        conn, role="dev", task_id=task["id"], slice_key="S2")
    assert memory_tiers.estimate_tokens(note["text"]) <= 500
    assert note["text"].count("- 当前目标：") == 1


def test_recitation_counts_toward_cold_packet_budget(conn, monkeypatch):
    """#377: 便签是固定小区块，计入整包预算且自身有界。"""
    monkeypatch.setattr(config, "RECITATION_ENABLED", True, raising=False)

    task, _wf = _recitation_task(conn)
    packet = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="step",
        slice_key="S2", prompt="## 工作流步骤 S2：实现 JWT 校验",
        budget_chars=1_000_000)
    assert packet.overrun_chars == 0
    section = next(
        s for s in packet.sections if s["name"] == "recitation")
    assert 0 < section["chars"] <= 1200
    assert len(packet.text) <= packet.budget_chars
