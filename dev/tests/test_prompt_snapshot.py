"""P1.11 prompt 单点化：协议字节快照 + run 类型分类唯一入口。

prompt 字节变化会直接改变 Agent 行为；这些测试锁定当前基线，重构后必须
逐字节一致，任何有意修改都要显式更新快照。
"""
from __future__ import annotations

import hashlib

from anvil.db import connect
from anvil.graph import nodes, render
from anvil.services.workflow import step_prompt

PROTOCOL_HASHES = {
    "ATTACHMENT_BUDGET": "4c70c54379099cb7c055f41ef354a8b46922a6e1ce98d852d7185f59d8db453c",
    "DELIVERABLE_MANIFEST": "5791e664b50697086a7544cc124ac21348058e30a59209097c809b603fcdfa90",
    "HUMAN_COMMUNICATION_PROTOCOL": "4da7f71acc96b1a7c88a67c5e76f248831dec3accb851e7888332d9461ec414f",
    "COLLABORATION_PROTOCOL": "0fe5da109d5b5bddca2902bdb567d9d73bd9aa277a168008b9c785eacdb9ba73",
    "DELEGATION_PROTOCOL": "13e210def59bb3acca093e3857ff1eacb659494afa5c63f5fb2a78b291e16bca",
    "DISPATCH_PROTOCOL": "103b24169422fbd1ac49f50ee5d8846ad95419536c9d55a34585697cecb742dd",
    "REPLY_DELEGATION_PROTOCOL": "8dc2a3d261ebe5d8c31c905f3c1028fb729354497dc4d1cb6e3eaf539ce83c1e",
    "PROTOCOL": "8b2b49ca2450547c45e0f9790bf802eff93f5ac63f0c67a13e075fbf5cb99385",
    "REPLY_PROTOCOL": "3b411915c2cfe56dd9e51dd0b04aa642dd28e89db84de89d6e22ba100b5f0530",
    "STEP_PROTOCOL": "2cee4cf33f4ea321c36e2eafeaba6d0c4ebc295b802bae3f5b803328031060c0",
    "FINDING_WRITE_PROTOCOL": "7c4c4ed0389507467bd04e6ce754da1add64245aaf063dd4c0a5277af10eb72a",
    "FINDING_PROTOCOL": "675a427fcc55805f623aa5bd24bcb6483e955472a9676698e08800c80f465cae",
    "STEP_FINDING_PROTOCOL": "a3586b7a665b2c4646a534c26c51130a0b310000810000408ec854bdf2f0a53b",
    "CLARIFY_PROTOCOL": "26336be8cf25d641ee6c03757eadbdacf55b3ccceddfc3e59cc354e1eea95e7a",
    "PLANNING_PROTOCOL": "c964cf9935ab3d0ee5f0c9e6a63d80daad13c7345e779b1799d5fb878b227354",
    "REVISION_PROTOCOL": "38587a52073dc173164ae2bef6f01afa71d46c9fc5f5296d442079a98300ac33",
}


def test_protocol_blocks_are_byte_stable():
    actual = {
        name: hashlib.sha256(getattr(render, name).encode()).hexdigest()
        for name in PROTOCOL_HASHES
    }
    assert actual == PROTOCOL_HASHES


# Restored packaged subagent templates (spec #404 review): graph render no
# longer exposes dead shadow constants, but the template bytes stay pinned.
RESTORED_SHARED_TEMPLATE_HASHES = {
    "shared/subagent": "3889d3a194d9ba895891dc5b890163ceae462c3e3ca1df9956ad8a6ff851daa7",
    "shared/subagent-audit": "9a9fd0072406f8406eb93a6f6ada4e87cc0556bb62a308fe88c01951bbcdec12",
}


def test_restored_subagent_templates_are_byte_stable():
    from anvil.prompts import prompt_text

    actual = {
        name: hashlib.sha256(prompt_text(name).encode()).hexdigest()
        for name in RESTORED_SHARED_TEMPLATE_HASHES
    }
    assert actual == RESTORED_SHARED_TEMPLATE_HASHES


STEP_GOLDEN = (
    "## 工作流步骤 S2：验证\n所属任务：任务\n工作流 ID：W1\n你的角色：tester\n"
    "依赖步骤（已完成）：S1\n验收标准：\n- 测试通过\n- 覆盖边界\n\n"
    "任务背景：\n描述\n\n步骤说明：\n运行测试\n\n"
    "契约（必须遵守，违反即视为失败）：\n本步骤契约：\n不得修改源码\n\n\n"
    "## 上游结果（必须纳入本次处理）\n- S1 执行：已完成\n\n"
    "## 上次决策/评审反馈（必须处理）\n补一个边界用例\n\n"
    '完成后必须执行：`anvil step submit W1 S2 --summary "完成摘要" '
    '--changed-paths "src/a.py,src/b.py"`。\n不要调用 `anvil task submit` / '
    "`anvil task claim`。\n"
)


def test_step_prompt_golden():
    workflow = {
        "id": "W1",
        "definition": {},
        "steps": [
            {"step_id": "S1", "title": "执行", "role_slug": "dev",
             "depends_on": [], "acceptance": [], "instructions": "",
             "summary": "已完成", "evidence": [], "contract": "", "kind": "execute"},
            {"step_id": "S2", "title": "验证", "role_slug": "tester",
             "depends_on": ["S1"], "acceptance": ["测试通过", "覆盖边界"],
             "instructions": "运行测试", "summary": None, "evidence": [],
             "contract": "不得修改源码", "feedback": "补一个边界用例",
             "recovery_count": 0, "kind": "execute", "evidence_required": False,
             "slice_key": "", "source_step_id": None},
        ],
    }
    assert step_prompt(
        workflow, workflow["steps"][1],
        {"id": "T1", "title": "任务", "description": "描述"},
    ) == STEP_GOLDEN


def test_run_prompt_kind_is_single_source(tmp_path):
    conn = connect(str(tmp_path / "p.db"))
    try:
        assert nodes._run_prompt_kind(
            conn, {"prompt": "[anvil:findings]\n复查"}) == "findings"
        assert nodes._run_prompt_kind(
            conn, {"prompt": "x", "step_id": "S1"}) == "step"
        assert nodes._run_prompt_kind(
            conn, {"prompt": "[anvil:plan]\n规划"}) == "planning"
        assert nodes._run_prompt_kind(
            conn, {"prompt": "[anvil:reply]\n回复"}) == "reply"
        assert nodes._run_prompt_kind(conn, {"prompt": "普通任务"}) == "task"

        step = {"prompt": "x", "step_id": "S1", "role_slug": "dev"}
        assert nodes._protocol_for_run(conn, step) == render.STEP_PROTOCOL
        finding_step = {**step, "task_id": "T1"}
        assert nodes._protocol_for_run(conn, finding_step) == render.STEP_PROTOCOL
        assert nodes._protocol_for_run(
            conn, {"prompt": "[anvil:findings]\n复查"}) == render.FINDING_PROTOCOL
        assert nodes._protocol_for_run(
            conn, {"prompt": "[anvil:plan]\n规划"}
        ) == render.PLANNING_PROTOCOL + "\n\n" + render.REVISION_PROTOCOL
        assert nodes._protocol_for_run(
            conn, {"prompt": "[anvil:reply]\n回复"}) == render.REPLY_PROTOCOL
        assert nodes._protocol_for_run(conn, {"prompt": "普通任务"}) == render.PROTOCOL
    finally:
        conn.close()


def test_execution_and_role_dialogue_rules_are_injected():
    from anvil.graph import render
    for name in ("STEP_PROTOCOL", "PROTOCOL"):
        text = getattr(render, name)
        assert "事务处理发言规范" in text
        assert "已完成／进行中／受阻" in text
        assert "【观点】【依据】【请求对方】" in text
    for name in ("STEP_PROTOCOL", "PROTOCOL", "PLANNING_PROTOCOL",
                 "REPLY_PROTOCOL"):
        assert "角色间对话规范" in getattr(render, name)
    assert "【结论】" in render.REPLY_PROTOCOL
    assert "待确认" in render.HUMAN_COMMUNICATION_PROTOCOL
    assert "5 句话内" in render.HUMAN_COMMUNICATION_PROTOCOL
    assert "2–4" in render.HUMAN_COMMUNICATION_PROTOCOL
    assert "文字回答" in render.HUMAN_COMMUNICATION_PROTOCOL


def test_clarify_protocol_folds_miss_delivery_angles_into_pre_closure_check():
    text = render.CLARIFY_PROTOCOL
    pre_closure = text.split("正常收束前检查", 1)[1].split("## 每轮收尾", 1)[0]
    assert "交付用途与接收人" in pre_closure
    assert "范围与非目标" in pre_closure
    assert "可验证的通过条件" in pre_closure
    assert "例外情形与任务收尾权限" in pre_closure
    assert (
        "若仍有两个都符合当前简报、但会作出不同任务承诺的方案，继续澄清"
        in pre_closure
    )


def test_clarify_protocol_has_overturned_decision_branch():
    text = render.CLARIFY_PROTOCOL
    assert "回答推翻了此前已写入简报的决定" in text
    assert "原决定 → 新决定 → 受影响的验收" in text
    assert "不再反问" in text


def test_clarify_protocol_requires_premises_and_forbids_placeholder_acceptance():
    text = render.CLARIFY_PROTOCOL
    assert "推荐若依赖尚未确认的前提" in text
    assert "不得把前提当作事实" in text
    assert "达到约定比例" in text
    assert "数字、规则或引用来源" in text


def test_planning_protocol_puts_coverage_and_five_tuple_at_top_of_section_a():
    text = render.PLANNING_PROTOCOL
    section_a = text.split("A. 角色足够", 1)[1].split("B. 角色评估", 1)[0]
    assert text.count("简报验收必须由你覆盖") == 1
    assert (
        section_a.index("简报验收必须由你覆盖")
        < section_a.index("先判断任务规模再选格式")
    )
    assert "acceptance 编号/原文" in section_a
    assert "执行步骤" in section_a
    assert "验证步骤" in section_a
    assert "可观察证据" in section_a
    assert "不满足时的处理" in section_a


def test_planning_protocol_states_brief_refs_are_server_expanded():
    text = render.PLANNING_PROTOCOL
    assert "服务端会在归一化时把序号展开成" in text
    assert "不要假设运行期能看到索引" in text
    assert "requirements[].acceptance_refs" in text
    assert "verification_contract.acceptance_refs" in text
    assert "high、critical 或不可逆" in text


def test_planning_protocol_scopes_landing_and_instructions_rules():
    text = render.PLANNING_PROTOCOL
    assert "任务级验收落在静态步骤" in text
    assert (
        "loop 的 `acceptance` 与 body 验证节点只承接本轮/本片相关验收"
        in text
    )
    assert "决定本步能否通过的条件" in text
    assert "不得只写进 instructions 后提交" in text


def test_planning_protocol_orders_acceptance_verification_before_shape():
    text = render.PLANNING_PROTOCOL
    section_a = text.split("A. 角色足够", 1)[1].split("B. 角色评估", 1)[0]
    assert (
        section_a.index("先按简报 acceptance 逐条写出验证方案")
        < section_a.index("先判断任务规模再选格式")
    )


def test_planning_protocol_scales_role_effort_to_task_size():
    """简单=最少执行角色并保留独立验证、中等=2–4、复杂=按里程碑并行；小任务不得全员并跑。"""
    text = render.PLANNING_PROTOCOL
    section_a = text.split("A. 角色足够", 1)[1].split("B. 角色评估", 1)[0]
    assert "简单任务" in section_a and "需要独立验收时另绑定验证角色" in section_a
    assert "全部相关交付 Loop 的聚合节点" in section_a
    assert "首片负责发布工作集" in section_a
    assert "显式引用本轮证据" in section_a
    assert "自动把该依赖改挂" not in section_a
    assert "中等任务" in section_a and "2–4 个角色" in section_a
    assert "复杂任务" in section_a and "里程碑" in section_a
    assert "不得拉起全员并跑" in section_a


def test_planning_protocol_does_not_extend_root_verification_matrix():
    text = render.PLANNING_PROTOCOL
    matrix = text.split("verification 矩阵", 1)[1].split("\n", 1)[0]
    for field in ("brief_ref", "evidence", "on_failure"):
        assert field not in matrix
