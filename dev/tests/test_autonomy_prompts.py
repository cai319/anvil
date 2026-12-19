"""#479 prompt/integration regressions: HITL prompt cleanup and autonomy rules.

The prompts are part of the public agent contract: execution-time non-gating
help must prefer peer negotiation / local retry and only real gating may
interrupt a human; pre-execution L1 interactions (clarify, draft approval) and
formal ``--decision`` gates must stay human-only and never be double-asked.
"""
from __future__ import annotations

from anvil.graph import render
from anvil.prompts import prompt_text


def test_human_protocol_states_autonomy_and_l1_boundaries_without_duplicates():
    text = render.HUMAN_COMMUNICATION_PROTOCOL
    # Executing roles negotiate / retry first; only real gating escalates.
    assert "协商" in text
    assert "重试" in text
    assert "真实 gating" in text
    assert "非 gating" in text
    assert "不生成阻塞待办" in text
    # Formal decision is a slice-run L1 gate that never downgrades.
    assert "--decision" in text
    assert "L1" in text
    assert "永不降级" in text
    assert "anvil-questions" in text
    # A question block already implies reply: no redundant marker instruction.
    assert "不要重复" in text or "不要再重复" in text or "不要重复加" in text
    assert "无论是否阻塞" not in text
    assert "但仍建议显式标记" not in text
    # L1 human-only gates stay protected and draft-ready uses --park.
    for gate in ("简报确认", "Workflow 草案审批", "最终评审", "真实风险门"):
        assert gate in text
    assert "--park" in text


def test_clarify_prompt_does_not_double_ask_need_reply():
    text = prompt_text("stages/clarify")
    assert "--need-reply" not in text
    assert "anvil-questions" in text
    # Structured block auto-marks reply; plain progress stays notification.
    assert "自动视为需要回复" in text
    assert "默认仅通知" in text


def test_plan_confirm_execute_uses_park_not_need_reply():
    text = prompt_text("workflow/plan-confirm-execute")
    assert "--need-reply" not in text
    assert "--park" in text
    assert "请确认" in text
    assert "交付件" in text


def test_planning_prompt_keeps_blockers_and_draft_approval_separate():
    text = prompt_text("stages/planning")
    assert "--need-reply" not in text
    assert "阻塞性问题" in text
    assert "不得提交 workflow 草案" in text
    assert "--park" in text
    assert "L1" in text or "审批" in text


def test_step_and_task_prompts_teach_peer_negotiation_and_real_gating():
    for name in ("stages/step", "stages/task"):
        text = prompt_text(name)
        assert "协商" in text
        assert "真实 gating" in text or "非 gating" in text
        assert "--decision" in text
    assert "重试" in prompt_text("stages/step")
