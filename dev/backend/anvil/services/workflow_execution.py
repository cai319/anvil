"""Workflow 执行层：推进、提交、重试/重启、租约续期与失败收口。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch

from .. import config, run_status
from ..util import ConflictError, jdumps, jloads, now_iso
from ..workflow_limits import (
    REWORK_CEILING_CLAMPED_EVENT, UNLIMITED_REWORK, rework_ceiling,
)
from .failure_taxonomy import PROVIDER_LIMIT_FAILURE_CLASSES
from . import failure_taxonomy
from . import (
    context_window_policy, dispatch_plan, durable_recovery, leases, ledger,
    readiness, reviews, slice_decisions, step_recovery, step_wake_budget,
    workflow_state,
)
from .workflow_common import (
    STEP_DONE, _assert_current_run, _assert_delegations_done,
    _step_activity, close_step_delegations, get_workflow,
    reconcile_loop_headers, record_slice_completion, workflow_lifecycle_lock,
)
from .workflow_definition import LOOP_HINT_PHASES, _loop_spec
from .workflow_review import _finalize_if_done


def _step_cycle(step: dict) -> str:
    """步骤所属 cycle：cycle_key 为权威字段，旧定义/旧行回退 slice_key。"""
    return str(step.get("cycle_key") or "").strip()


def _slice_stage_ids(workflow: dict, slice_prefix: str) -> list[str]:
    """该切片实际定义的直接阶段 id（来自当前 workflow 行，按声明顺序）。

    不同任务的 loop body 可以完全不同；提示词只描述本 workflow 实际展开的
    阶段，不再假设固定的 execute → verify → fix → verify2 → decide。
    """
    stages: list[str] = []
    prefix = slice_prefix + "."
    for other in workflow.get("steps") or []:
        step_id = str(other.get("step_id") or "")
        if not step_id.startswith(prefix):
            continue
        suffix = step_id[len(prefix):]
        if not suffix or "." in suffix:
            # 只取该切片的直接阶段；嵌套 loop 的内部步骤不计入。
            continue
        if suffix not in stages:
            stages.append(suffix)
    return stages


def step_prompt(workflow: dict, step: dict, task: dict | None) -> str:
    """注入给角色的步骤说明（替代任务级协议）。"""
    deps = "、".join(step["depends_on"]) or "无"
    acceptance = "\n".join(f"- {a}" for a in step["acceptance"]) or "-（无）"
    contract = (step.get("contract") or "").strip()
    dep_contracts = []
    dep_results: list[str] = []
    by_id = {x["step_id"]: x for x in workflow.get("steps", [])}
    for d in step["depends_on"]:
        up = by_id.get(d) or {}
        if (up.get("contract") or "").strip():
            dep_contracts.append(f"[{d} {up.get('title','')}] {up['contract'].strip()}")
        if (up.get("summary") or "").strip():
            dep_results.append(
                f"- {d} {up.get('title','')}：{up['summary'].strip()}")
        for ev in up.get("evidence") or []:
            if not isinstance(ev, dict):
                continue
            ref = ev.get("ref") or ev.get("label")
            if ref:
                dep_results.append(
                    f"  · 证据 [{ev.get('kind', 'note')}] {ref}")
    dep_results_block = ""
    if dep_results:
        dep_results_block = (
            "\n## 上游结果（必须纳入本次处理）\n"
            + "\n".join(dep_results) + "\n")
    contracts_block = ""
    if contract or dep_contracts:
        contracts_block = "\n契约（必须遵守，违反即视为失败）：\n"
        if dep_contracts:
            contracts_block += "上游契约：\n" + "\n".join(f"- {c}" for c in dep_contracts) + "\n"
        if contract:
            contracts_block += f"本步骤契约：\n{contract}\n"
    artifact_spec = step.get("artifact") or {}
    artifact_block = ""
    if artifact_spec:
        artifact_lines = [
            f"- 共享分支：{artifact_spec.get('branch')}"
            "（canonical 交付根；任务工作区只是工作副本）"
        ]
        if artifact_spec.get("commit"):
            artifact_lines.append(f"- 期望 commit：{artifact_spec['commit']}")
        for item in artifact_spec.get("files") or []:
            artifact_lines.append(
                f"- 必需文件：{item.get('path')}（sha256 {item.get('sha256')}）")
        artifact_block = (
            "\n## 产物落盘要求（共享分支 canonical）\n"
            "设计/契约产物必须提交并推送到下列共享分支；任务工作区的改动不算交付。"
            "提交/审批时引擎会校验分支、commit 与文件 sha256，缺失或不匹配会阻止通过。\n"
            + "\n".join(artifact_lines) + "\n")
    title = (task or {}).get("title") or ""
    desc = (task or {}).get("description") or ""
    mention_cmd = (f"anvil task mention {task['id']} --to cindy"
                   if task and task.get("id") else "anvil task mention <任务ID> --to cindy")
    base = (
        f"## 工作流步骤 {step['step_id']}：{step['title']}\n"
        f"所属任务：{title}\n"
        f"工作流 ID：{workflow['id']}\n"
        f"你的角色：{step['role_slug']}\n"
        f"依赖步骤（已完成）：{deps}\n"
        f"验收标准：\n{acceptance}\n\n"
        f"任务背景：\n{desc}\n\n"
        f"步骤说明：\n{step['instructions'] or '（无额外说明，按标题与验收标准执行）'}\n"
        f"{contracts_block}"
        f"{artifact_block}\n"
    )
    feedback = (step.get("feedback") or "").strip()
    feedback_block = ""
    if feedback:
        feedback_block = f"\n## 上次决策/评审反馈（必须处理）\n{feedback}\n"

    evidence = step.get("evidence") or []
    evidence_block = ""
    if step.get("evidence_required") or evidence:
        supplied = "\n".join(
            f"- [{e.get('kind', 'note')}] {e.get('ref') or e.get('label') or ''}"
            for e in evidence if isinstance(e, dict)) or "-（尚未提交）"
        evidence_block = (
            "\n## 证据要求\n"
            "提交时必须附可核验证据（文件/测试/命令输出/产物/URL），不要只写摘要。\n"
            "证据 JSON 为数组："
            "[{\"kind\":\"file|test|command|artifact|url|note\",\"ref\":\"...\","
            "\"label\":\"...\"}]；文件证据只能使用 repo 或 agent home 内的相对路径。\n"
            f"已提交证据：\n{supplied}\n")


    failure_reason = (step.get("failure_reason") or "").strip()
    recovery_block = ""
    if int(step.get("recovery_count") or 0) > 0 and failure_reason:
        recovery_block = (
            f"\n## 自动恢复重跑（第 {step['recovery_count']} 次）\n"
            f"上次失败原因：{failure_reason}\n"
            "先确认该原因是否已消除；环境/进程类问题可直接继续，"
            "任务本身的问题请在 comment 中说明并调整方案。\n")
    # #368: a technical failure clears the Slice Native Session; the retry CIC
    # carries a bounded structured note of the failed attempt instead of a
    # resumed conversation.
    failure_note = (step.get("failure_note") or "").strip()
    if failure_note:
        recovery_block += (
            "\n## 上次技术失败注记（本次从新的空会话重试，原会话已清空）\n"
            f"{failure_note}\n")

    # 平铺步骤自成一个 cycle（cycle_key == step_id），不是切片闭环。
    slice_key = _step_cycle(step)
    if slice_key == str(step.get("step_id") or ""):
        slice_key = ""
    if slice_key:
        source = str(step.get("source_step_id") or "").strip()
        if not source:
            source = ".".join(step["step_id"].split(".")[:-2])
        slice_prefix = f"{source}.{slice_key}" if source else slice_key
        slice_label = slice_key
    elif step.get("kind") != "external" and "." in step["step_id"]:
        slice_prefix = step["step_id"].split(".", 1)[0]
        slice_label = slice_prefix
    else:
        slice_prefix = ""
        slice_label = ""
    loop_block = ""
    if slice_prefix:
        stage_ids = _slice_stage_ids(workflow, slice_prefix)
        stage_text = " → ".join(stage_ids) if stage_ids else "（以 workflow 定义为准）"
        loop_block = (
            f"\n## 所属切片 {slice_label} 的闭环\n"
            f"本切片实际定义的阶段：{stage_text}。"
            "不同任务的阶段由规划者按需设计，可能不同。"
            "你只负责其中一步；整片步骤完成后再由决策角色评估，approve 后才进入下一片。"
            "如果决策打回，被退回的步骤会带着反馈重跑。\n"
        )

    if step.get("kind") == "plan_slices":
        loop = (workflow.get("definition") or {}).get("loop")
        if not isinstance(loop, dict):
            # 新模型（T21）：盘点步骤产出运行时 cycles，供后续 step-level loop
            # 通过 `cycles.from_step` 消费；不再套用顶层 loop 模板。
            definition = workflow.get("definition") or {}
            consumers: list[tuple[str, list[dict]]] = []
            for wf_step in definition.get("steps") or definition.get("children") or []:
                if not isinstance(wf_step, dict):
                    continue
                candidate = wf_step.get("loop")
                if not isinstance(candidate, dict):
                    continue
                src = candidate.get("cycles")
                if isinstance(src, dict) and str(
                        src.get("from_step") or "").strip() == step["step_id"]:
                    body = [
                        item for item in (candidate.get("body") or [])
                        if isinstance(item, dict)
                    ]
                    consumers.append((
                        str(wf_step.get("id") or wf_step.get("step_id") or "loop"),
                        body,
                    ))
            body_lines: list[str] = []
            for loop_id, body in consumers:
                ids = [
                    str(item.get("logical_step_id") or item.get("id") or "")
                    for item in body if str(item.get("logical_step_id")
                                           or item.get("id") or "").strip()
                ]
                deps = [
                    f"{item.get('logical_step_id') or item.get('id')}"
                    f"<-{','.join(str(d) for d in (item.get('depends_on') or []))}"
                    for item in body
                    if item.get("depends_on")
                ]
                body_lines.append(
                    f"- loop `{loop_id}` 获批 Logical Steps（必须精确覆盖）："
                    + " → ".join(ids)
                    + (("；依赖：" + "；".join(deps)) if deps else ""))
            consumer_block = (
                "\n".join(body_lines) + "\n" if body_lines else "")
            producer_block = (
                "\n## 盘点与 Cycle Split Plan 职责\n"
                "你是本任务专属的 Split Planner。你负责基于对项目的实际理解"
                "（目录结构、模块边界、依赖关系、风险面）把工作拆成若干可独立验收的 "
                "cycles（迭代单元），并产出 Cycle Split Plan。先盘点项目并用 "
                "`anvil task comment` 发布盘点结论；本步骤只做盘点与拆分，不执行"
                "具体工作。\n"
                + consumer_block
                + "写好后执行：\n"
                f"`anvil step plan {workflow['id']} {step['step_id']} --file <cycles.json>`"
                "（或完整 Split Plan："
                f"`anvil workflow split-plan {workflow['id']} --file <plan.json> --publish`）\n"
                "cycles JSON 格式：{\"rationale\":\"盘点依据\",\"cycles\":[{\"key\":\"auth\","
                "\"title\":\"认证模块\",\"delivers\":[\"用户可完成登录\"],"
                "\"acceptance\":[\"认证用例通过\"],\"entry\":[\"依赖已就绪\"],"
                "\"blocked_by\":[]}]}。\n"
                "完整 Cycle Split Plan 可为每个 cycle 声明 `slice_order`、"
                "`logical_steps`、`materials`（至少一个，`must_read` 需 digest 或 "
                "archived_path）、`entry_logical_step_id` 与 `role_overrides`。\n"
                "规则（发布前精确校验；失败无部分写入；重复提交/发布幂等）：\n"
                "- 每个 cycle 必须精确覆盖获批 Loop Body 的全部 Logical Step 各一次，"
                "不得缺失、多出或重复；\n"
                "- 依赖必须与获批 Loop Body 的 `depends_on` 一致，`slice_order` 必须"
                "依赖在前；首片 `entry_logical_step_id` 必须是第一个 slice 且无未满足依赖；\n"
                "- 每个 cycle 必须写非空 `delivers`、`acceptance` 与至少一个物料；"
                "最多 50 个 cycles、展开最多 200 个 slices；\n"
                "- `role_overrides` 只能引用获批 Logical Step，角色必须在获批 "
                "workflow/roster 授权内且不得与 verifier 相同；\n"
                "- `blocked_by` 只能引用更早的 cycle key，未阻塞的 cycle 可并行；\n"
                "- cycles 只描述迭代单元，**不得指定角色或 loop 阶段**（不要写 "
                "role/execute_role/verify_role/decide 等），角色与阶段来自 workflow 中"
                "消费这些 cycles 的 step-level loop 的 `body`；该 body 由规划者为"
                "本任务设计，不是固定模板，每个 cycle 都会按它展开；\n"
                "- 服务端会把 cycles 存到本步骤，供后续 loop 通过 "
                "`cycles.from_step` 引用；\n"
                "- 项目为空或没有可拆分范围时，提交空 cycles 并在 "
                "`no_cycles_reason` 中说明原因；\n"
                "- 不要调用 `anvil step submit` / `anvil task submit` / "
                "`anvil task claim`。\n"
            )
            return base + producer_block + feedback_block + recovery_block
        phase_labels = {
            "scope": "切片范围（可选）", "execute": "执行", "verify": "验证",
            "fix": "修复", "verify2": "复验", "decide": "决策",
        }
        # 旧兼容顶层 loop：服务端只生成 execute/verify/fix/verify2/decide
        # （fix/verify2 未声明时继承 execute/verify）。提示词按该 loop 实际声明
        # 的阶段与角色描述，并明确它只为兼容保留。
        execute_role = str(_loop_spec(loop, "execute").get("role") or "")
        verify_role = str(_loop_spec(loop, "verify").get("role") or "")
        decision_role = str(_loop_spec(loop, "decide").get("role") or "")
        default_roles = {
            "scope": decision_role,
            "execute": execute_role,
            "verify": verify_role,
            "fix": execute_role,
            "verify2": verify_role,
            "decide": decision_role,
        }
        phase_lines: list[str] = []
        generated: list[str] = []
        for phase in LOOP_HINT_PHASES:
            spec = loop.get(phase)
            declared = isinstance(spec, dict)
            if phase == "scope" and not declared:
                continue
            role = str((spec.get("role") if declared else "") or default_roles[phase])
            label = phase_labels[phase]
            suffix = "" if declared else "（未显式声明，默认继承）"
            title = str(spec.get("title") or "").strip() if declared else ""
            phase_lines.append(
                f"- {label}: 角色 {role}{suffix}" + (f" · {title}" if title else ""))
            generated.append(phase)
        sequence = " → ".join(generated)
        loop_block = (
            "\n## 切片计划职责（旧兼容 loop，仅为兼容保留）\n"
            "当前 workflow 使用旧版顶层 loop 模板。新任务不应再规划这种固定形状；"
            "应由 Cindy 使用 `kind=plan_slices` 生产步骤 + step-level consumer loop"
            "（`cycles: {\"from_step\": \"<生产步骤>\"}`），并为该任务设计自定义 `body`。\n"
            "你负责基于对项目的实际理解（目录结构、模块边界、依赖关系、风险面）把项目切成"
            "若干可独立闭环的切片。先盘点项目并用 `anvil task comment` 发布盘点结论；"
            "本步骤只做切片，不执行切片内的具体工作。\n"
            + ("本 loop 实际声明的阶段：\n" + "\n".join(phase_lines) + "\n"
               if phase_lines else "")
            + "切片写好后执行：\n"
            f"`anvil step plan {workflow['id']} {step['step_id']} --file <slices.json>`\n"
            "JSON 格式：{\"rationale\":\"切片依据\",\"slices\":[{\"id\":\"auth\","
            "\"title\":\"认证与授权模块\",\"scope_paths\":[\"src/auth/**\"],"
            "\"objective\":\"...\",\"instructions\":\"...\",\"acceptance\":[...],"
            "\"execute_steps\":[{\"id\":\"static\","
            "\"title\":\"静态审计\",\"instructions\":\"...\",\"acceptance\":[...]}]}]}。\n"
            f"每提交一个 slice 就代表一轮完整 loop（{sequence}）；"
            "slices 的数量就是你反馈的 loop 轮数。\n"
            "切片只描述工作范围、粒度与轮数，**不得指定角色或 loop 阶段**"
            "（不要写 execute_role/verify_role/fix_role/verify2_role/decision_role/lead_role，"
            "也不要给 execute_steps 写 role）；角色由 Cindy 在 workflow 的 loop 定义中声明，"
            "服务端会按该定义展开。\n"
            "切片可写 `entry`（本片入口准则）与 `acceptance`（本片追加出口准则）；"
            "它们会与 loop 阶段的 entry/acceptance 合并，阶段准则不可删除或弱化。"
            "不需要回看任务简报：简报验收已由 Cindy 在 workflow 中承接。\n"
            f"如果你认为 loop 结构（阶段/角色/轮次）需要调整，用 `{mention_cmd} \"具体诉求\"` "
            "反馈，然后停止本轮等待 Cindy 的新 workflow；不要在旧模板下继续提交切片计划。\n"
            "切片 id 只能使用字母/数字/_/-，且不得重复。服务端会为每片按上述阶段生成 "
            f"{sequence} 闭环；下一片在上一片决策通过后开始。\n"
            "如果项目为空或没有可审计范围，可提交空 slices 并在 rationale 中说明。\n"
            "不要调用 `anvil step submit` / `anvil task submit` / `anvil task claim`。\n"
        )
        return base + loop_block + feedback_block + recovery_block

    if step.get("kind") == "decision":
        targets: list[str] = []
        for tid in (step.get("on_reject") or []):
            t = by_id.get(tid) or {}
            lines = [
                f"- {tid} {t.get('title', '')}（执行角色 {t.get('role_slug', '')}，"
                f"当前状态 {t.get('status', '')}）"
            ]
            if t.get("summary"):
                lines.append(f"  summary: {t['summary']}")
            if t.get("acceptance"):
                lines.append("  acceptance: " + "；".join(t["acceptance"]))
            if t.get("contract"):
                lines.append(f"  contract: {t['contract']}")
            targets.append("\n".join(lines))
        target_block = "\n".join(targets) or "-（无）"
        dep_ids = list(step["depends_on"])
        if slice_prefix:
            # 决策要评估整片，而不只是直接依赖 verify2：把同前缀的步骤全部列出。
            dep_ids = [
                x["step_id"] for x in workflow.get("steps", [])
                if x["step_id"].startswith(slice_prefix + ".")
                and x["step_id"] != step["step_id"]
            ]
        dep_outputs: list[str] = []
        for did in dep_ids:
            up = by_id.get(did) or {}
            lines = [
                f"- {did} {up.get('title', '')}（{up.get('role_slug', '')}，"
                f"{up.get('status', '')}）"
            ]
            if up.get("summary"):
                lines.append(f"  summary: {up['summary']}")
            if up.get("acceptance"):
                lines.append("  acceptance: " + "；".join(up["acceptance"]))
            dep_outputs.append("\n".join(lines))
        dep_output_block = "\n".join(dep_outputs) or "-（无）"
        return (
            base
            + loop_block
            + evidence_block
            + "\n## 本切片依赖步骤产出（决策依据）\n"
            + dep_output_block + "\n"
            + "\n## 决策职责\n"
            "你是本切片的决策角色。只审阅依赖步骤的产出、证据与验收标准，"
            "不要亲自实现具体工作。决策前逐条核对验收标准；通过时写明放行依据与剩余风险，"
            "打回时逐条列出必须修改的问题、验收口径与复验要求。\n"
            "\n## 逐项验收判定\n"
            "引擎已在 verify 阶段重跑锁定检查并写入绿跑证据（验收证据只由引擎产生）。"
            "验收项 verdict 为 met / unmet / n.a.；引擎检查失败的项是 unmet，"
            "无法判定（harness 错误、未跑完）的项是 unknown。存在 unmet 或 unknown 时不能通过。"
            "manual 项必须由你判定，用 --verdicts-file 提交："
            "[{\"id\":\"m1\",\"status\":\"met|unmet|n.a.\",\"evidence_refs\":[\"...\"]}]；"
            "漏交 manual 项会保持 unknown 并阻止通过；引擎 verdict 不可覆盖。\n"
            f"重做次数：{step.get('rework_count', 0)} / "
            f"{'不限' if int(step.get('max_rework') or 0) < 0 else step.get('max_rework', 0)}\n"
            f"可打回的目标步骤（on_reject）：\n{target_block}\n"
            f"决策权限：{reviews.authority_of(step)}"
            "（ai=AI 可决定；human=等待自然人；joint=AI 只能建议通过，自然人确认）\n"
            + feedback_block
            + recovery_block
            + "\n完成后执行：\n"
            f"- 通过：`anvil step decide {workflow['id']} {step['step_id']} "
            "--approve --feedback \"结论\" --verdicts-file verdicts.json`\n"
            f"- 打回：`anvil step decide {workflow['id']} {step['step_id']} "
            "--reject --feedback \"具体问题与修改要求\"`\n"
            f"- 证据不足/风险超限：`anvil step escalate {workflow['id']} {step['step_id']} "
            "--reason \"原因\"`\n"
            "不要调用 `anvil step submit` / `anvil task submit` / `anvil task claim`。\n"
        )

    is_scope = bool(_step_cycle(step)) and step["step_id"].endswith(".scope")
    slice_spec_block = ""
    if is_scope:
        slice_spec_block = (
            "\n## 切片 spec（scope 提交必填）\n"
            "scope 阶段用结构化 spec 固化本切片的执行契约，供引擎在 base 上跑红校验。\n"
            "JSON 字段：acceptance（数组，每项 {id?, kind, criterion, verification|evidence}，"
            "kind 只能是 test/command/file_assert/manual）、seam、out_of_scope、contract、"
            "deliverables、stubs（[{path, signatures:[...]}]）。\n"
            "test 项用结构化验证方式：{\"pytest\":{\"paths\":[\"tests/...\"],"
            "\"args\":[\"-q\"],\"plugins\":[]}}；绿地切片先写抛 NotImplementedError 的 "
            "接口 stub，再写测试。"
            "command 项用 {\"cmd\":\"python -m app --check\",\"exit_code\":1}，"
            "必须声明断言失败退出码，否则不可锁定；"
            "file_assert 项用 {\"path\":\"reports/out.md\",\"contains\":\"PASS\"}，"
            "由引擎原生判定文件缺失/内容不符（红）与匹配（绿）；"
            "manual 项用 {\"judge\":\"human|decide\",\"method\":\"...\"}，"
            "不由引擎执行，留给 decide 阶段判定。"
            "未知字段与非法 kind 会被服务端拒绝。\n")
    submit_cmd = (f"anvil step submit {workflow['id']} {step['step_id']} "
                  "--summary \"完成摘要\"")
    if is_scope:
        submit_cmd = (f"anvil step submit {workflow['id']} {step['step_id']} "
                      "--summary \"完成摘要\" --slice-spec-file slice-spec.json")
    if step.get("evidence_required"):
        submit_cmd += " --evidence-file evidence.json"
    submit_cmd += ' --changed-paths "src/a.py,src/b.py"'
    verify_block = ""
    if (_step_cycle(step)
            and step["step_id"].endswith((".verify", ".verify2"))):
        verify_block = (
            "\n## 验证职责\n"
            "你只整理与复核验收证据，不要提交“通过/已通过”结论；引擎会在本步骤提交后"
            "重跑锁定检查，逐项判定由 decide 记录。报告独立复核的证据、问题与无法复现项即可。\n")
    return (
        base
        + loop_block
        + evidence_block
        + dep_results_block
        + slice_spec_block
        + verify_block
        + feedback_block
        + recovery_block
        + f"\n完成后必须执行：`{submit_cmd}`。\n"
        "不要调用 `anvil task submit` / `anvil task claim`。\n"
    )


def _emit_dispatch_deferred_once(conn: sqlite3.Connection, wf: dict,
                                 step: dict, role: str | None,
                                 payload: dict) -> bool:
    """Emit dispatch.deferred once per unchanged reason (avoid per-tick spam)."""
    row = conn.execute(
        "SELECT payload_json FROM events WHERE event_type='dispatch.deferred' "
        "AND task_id=? AND step_id=? ORDER BY id DESC LIMIT 1",
        (wf["task_id"], step["step_id"])).fetchone()
    if row is not None:
        try:
            if json.dumps(jloads(row["payload_json"], {}), ensure_ascii=False,
                          sort_keys=True) == json.dumps(
                              payload, ensure_ascii=False, sort_keys=True):
                return False
        except Exception:  # noqa: BLE001
            pass
    ledger.emit(
        conn, "dispatch.deferred", task_id=wf["task_id"],
        workflow_id=wf["id"], execution_no=wf.get("execution_no"),
        step_id=step["step_id"], slice_key=step.get("cycle_key"),
        actor_type="system", actor="scheduler",
        payload=payload)
    return True


def explain_dispatch(conn: sqlite3.Connection, wf: dict) -> dict:
    """诊断 pending 步骤为何没有被 advance 激活（只读，不改变状态）。

    #478: backed by the same read-only dispatch plan the scheduler executes,
    so API/CLI explanations, shadow comparisons and dispatch decisions cannot
    drift; batch preloading keeps the query count independent of Slice count.
    """
    wid = str(wf.get("id") or "")
    if wf.get("status") != "running":
        return {"workflow_status": wf.get("status"), "pending": [],
                "note": "workflow is not running; advance will not dispatch"}
    plan = dispatch_plan.explain(conn, wid)
    pending: list[dict] = []
    for item in plan.get("pending") or []:
        pending.append({
            "step_id": item["slice_id"],
            "slice_id": item["slice_id"],
            "status": item.get("status"),
            "role_slug": item.get("role_slug"),
            "reasons": list(item.get("reasons") or []),
            "ready": bool(item.get("ready")),
            "blocked_reason": item.get("blocked_reason"),
            "blocked": item.get("blocked"),
            "action": item.get("action"),
            "resource": item.get("resource"),
            "priority": list(item.get("priority") or []),
            "dispatch_policy": item.get("dispatch_policy"),
            "governance": item.get("governance"),
            "lease": item.get("lease"),
        })
    return {
        "workflow_status": wf.get("status"),
        "pending": pending,
        "dispatches": plan.get("dispatches") or [],
        "resources": plan.get("resources") or {},
        "summary": plan.get("summary") or {},
        "mode": plan.get("mode"),
        "generated_at": plan.get("generated_at"),
    }


def advance(conn: sqlite3.Connection, wid: str, starter=None) -> dict:
    """串行化工作流推进；跨进程用 task 生命周期锁，抢不到锁则本轮跳过。"""
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    with workflow_lifecycle_lock(conn, task_id, required=False) as acquired:
        if not acquired:
            return {
                "started": [], "waiting_human": [], "held": [], "busy": True,
                "done": bool(wf and wf["status"] == "done"),
            }
        result = _advance_locked(conn, wid, starter)
        if isinstance(result, dict):
            result.setdefault("busy", False)
        return result


def _clamp_unlimited_rework(conn: sqlite3.Connection, wid: str) -> bool:
    """#371: tighten existing ``max_rework=-1`` rows to the configured ceiling.

    Creation already persists the effective limit; this covers workflows created
    before the ceiling was enabled (or inserted by a revision/slice plan) so the
    guard applies before the next automatic reject -> rework decision.
    """
    ceiling = rework_ceiling()
    if ceiling <= 0:
        return False
    rows = conn.execute(
        "SELECT step_id FROM workflow_steps WHERE workflow_id=? AND max_rework=?",
        (wid, UNLIMITED_REWORK)).fetchall()
    clamped = False
    for row in rows:
        changed = workflow_state.update_step_fields(
            conn, wid, row["step_id"], {"max_rework": ceiling},
            extra_where="max_rework=?", extra_params=(UNLIMITED_REWORK,),
            touch_updated_at=False)
        if changed:
            clamped = True
            ledger.emit(
                conn, REWORK_CEILING_CLAMPED_EVENT, workflow_id=wid,
                step_id=row["step_id"], actor_type="system", actor="workflow",
                payload={"requested_max_rework": UNLIMITED_REWORK,
                         "effective_max_rework": ceiling,
                         "source": "advance"})
    return clamped


def _advance_locked(conn: sqlite3.Connection, wid: str, starter=None) -> dict:
    """推进工作流：只读计划 → 单事务提交（#478）；保留旧调度回滚/影子比对。"""
    mode = dispatch_plan.dispatch_mode()
    if mode == dispatch_plan.MODE_LEGACY:
        return _legacy_advance_locked(conn, wid, starter)

    wf = get_workflow(conn, wid)
    if not wf or wf["status"] != "running":
        return {"started": [], "done": wf is not None and wf["status"] == "done"}
    if _clamp_unlimited_rework(conn, wid):
        wf = get_workflow(conn, wid)
    # loop header 是聚合节点：先按 slice 状态收口，再让依赖它的下游步骤可派发。
    if reconcile_loop_headers(conn, wid):
        wf = get_workflow(conn, wid)

    if mode == dispatch_plan.MODE_SHADOW:
        plan = dispatch_plan.build_plan(conn, wid)
        legacy_decisions: dict = {}
        result = _legacy_advance_locked(
            conn, wid, starter, decisions=legacy_decisions, prepared_wf=wf)
        comparison = dispatch_plan.compare_decisions(legacy_decisions, plan)
        payload = dispatch_plan.record_shadow(
            conn, wid, comparison, task_id=str(wf.get("task_id") or "") or None)
        conn.commit()
        result["shadow"] = payload
        result["plan_summary"] = plan["summary"]
        return result

    plan = dispatch_plan.build_plan(conn, wid)
    committed = dispatch_plan.commit_plan(
        conn, plan, starter=starter, commit=True)
    _finalize_if_done(conn, wid)
    wf = get_workflow(conn, wid)
    all_done = wf is not None and wf["status"] == "done"
    return {
        "started": committed["started"],
        "waiting_human": committed["waiting_human"],
        "done": all_done,
        "deferred": committed["deferred"],
        "failed": committed["failed"],
        "skipped": committed["skipped"],
        "plan_summary": plan["summary"],
    }


def _legacy_advance_locked(conn: sqlite3.Connection, wid: str, starter=None, *,
                           decisions: dict | None = None,
                           prepared_wf: dict | None = None) -> dict:
    """旧内联调度（回退开关 + 影子比对基线，保留 #469 语义）。

    starter(role, task_id, prompt, step) -> run dict（由 scheduler/API 注入）。
    同一工作流内同角色一次只有 running/submitted 步骤；全局该角色已有活跃 run 时也跳过。
    """
    decision_log = decisions if decisions is not None else {}

    def _rec(step: dict, action: str, reason: str, **extra) -> None:
        if str(step.get("slice_kind") or "") == "loop_header":
            return
        sid = str(step.get("slice_id") or step.get("step_id") or "")
        if sid:
            decision_log[sid] = {
                "slice_id": sid, "action": action, "reason": reason, **extra}

    if prepared_wf is not None:
        wf = prepared_wf
        if not wf or wf["status"] != "running":
            return {"started": [], "done": wf is not None and wf["status"] == "done"}
    else:
        wf = get_workflow(conn, wid)
        if not wf or wf["status"] != "running":
            return {"started": [], "done": wf is not None and wf["status"] == "done"}
        if _clamp_unlimited_rework(conn, wid):
            wf = get_workflow(conn, wid)
        # loop header 是聚合节点：先按 slice 状态收口，再让依赖它的下游步骤可派发。
        if reconcile_loop_headers(conn, wid):
            wf = get_workflow(conn, wid)
    steps = wf["steps"]
    by_id = {s["step_id"]: s for s in steps}
    task = conn.execute("SELECT * FROM tasks WHERE id=?", (wf["task_id"],)).fetchone()
    started: list[str] = []
    waiting_human: list[str] = []
    now_dt = datetime.now(timezone.utc)
    # #469: one readiness oracle drives the Lane failure barrier and the
    # dependency/backoff gates; retrying slices dispatch before fresh pending.
    readiness_map = readiness.evaluate(
        steps, now=now_dt,
        awaiting_human=readiness.awaiting_human_ids(conn, wid, steps),
    )
    structural_reasons = {
        readiness.DEPENDENCY, readiness.FAILED_DEPENDENCY,
        readiness.LANE_BARRIER, readiness.CYCLE_GATE,
        readiness.RETRY_BACKOFF,
    }

    def _retrying(step: dict) -> bool:
        return bool(
            int(step.get("recovery_count") or 0) > 0
            or (step.get("failure_reason") and step.get("next_retry_at")))

    ordered_steps = sorted(
        enumerate(steps),
        key=lambda pair: (0 if _retrying(pair[1]) else 1, pair[0]))
    for _original_index, s in ordered_steps:
        if s["status"] != "pending":
            continue
        # 自动恢复的指数退避：未到 next_retry_at 前不重新拉起。
        retry_at = s.get("next_retry_at")
        if retry_at:
            try:
                when = datetime.fromisoformat(retry_at)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                if when > now_dt:
                    _rec(s, "defer", "retry_backoff")
                    continue
            except (ValueError, TypeError):
                pass
        decision = readiness_map.get(s["step_id"])
        if isinstance(decision, readiness.Blocked) \
                and decision.reason in structural_reasons:
            _rec(s, "defer", decision.reason)
            continue
        if isinstance(decision, readiness.Blocked) \
                and decision.reason == readiness.AWAITING_HUMAN \
                and not (s.get("kind") == "decision"
                         and reviews.authority_of(s) == "human"):
            _rec(s, "defer", "awaiting_human")
            continue
        if any(by_id.get(d, {}).get("status") not in STEP_DONE for d in s["depends_on"]):
            _rec(s, "defer", "dependency")
            continue
        # 绿跑尚未终态时先不派发 decide（含 human authority 的开包）：等到
        # 作业结束后调度器下一轮 advance 自然重派，判定链看到的是终态证据。
        if s.get("kind") == "decision":
            pending_green = _pending_green_checks(conn, wf, s)
            if pending_green:
                _emit_dispatch_deferred_once(
                    conn, wf, s, s.get("role_slug"),
                    {"reason": "green_checks_pending", "jobs": pending_green})
                _rec(s, "defer", "green_checks_pending")
                continue
        # human authority decision: no AI decider run at all — dependencies are
        # enough to open the packet and put it in the human inbox.
        if s.get("kind") == "decision" and reviews.authority_of(s) == "human":
            now = now_iso()
            if not workflow_state.transition_step(
                    conn, wid, s["step_id"], "submitted",
                    from_statuses=("pending",),
                    fields={"submitted_at": now},
                    expressions=(("summary=COALESCE(summary, ?)",
                                  ("等待人工决策",)),),
                    now=now):
                _rec(s, "defer", "race")
                continue  # 并发写者已推进该步骤，不重复开包
            reviews.ensure_packet(
                conn, wf, {**s, "summary": None, "status": "submitted"},
                created_by="system", commit=False)
            _step_activity(conn, wf["task_id"], None, s, "submitted", "等待人工决策")
            waiting_human.append(s["step_id"])
            _rec(s, "waiting_human", "human_authority_decision")
            continue
        role = s["role_slug"]
        if not role:
            _rec(s, "defer", "no_role")
            continue
        from . import roles as roles_service
        role_row = roles_service.get(conn, role)
        if role_row is not None and not role_row.get("enabled", True):
            fail_now = now_iso()
            workflow_state.transition_step(
                conn, wid, s["step_id"], "failed", from_statuses=("pending",),
                fields={"failure_reason": "role_unavailable",
                        "summary": f"角色 {role} 已禁用，无法派发",
                        "ended_at": fail_now}, now=fail_now)
            _step_activity(
                conn, wf["task_id"], role, s, "failed",
                f"角色 {role} 已禁用，无法派发；启用角色后人工重试该步骤。")
            ledger.emit_activity(
                conn, task_id=wf["task_id"],
                role_slug="workflow",
                kind="comment",
                payload=jdumps({"body": f"步骤「{s.get('title') or s['step_id']}」的角色 "
                                 f"{role} 已禁用，步骤已标记 failed；"
                                 "请启用角色后在任务详情重试。"}),
                now=fail_now)
            try:
                durable_recovery.record_terminal_failure(
                    conn, wf, {**s, "status": "failed",
                               "failure_reason": "role_unavailable"},
                    reason=f"角色 {role} 已禁用，无法派发",
                    failure_class="role_unavailable", now=fail_now)
            except Exception:  # noqa: BLE001 — escalation must not block advance
                pass
            _rec(s, "fail", "role_unavailable")
            continue
        if conn.execute(
            "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND role_slug=? "
            "AND status IN ('running','submitted')", (wid, role)
        ).fetchone():
            _rec(s, "defer", "role_busy")
            continue
        if conn.execute(
            "SELECT 1 FROM runs WHERE role_slug=? AND status IN "
            f"({run_status.sql_placeholders(run_status.EXECUTING_RUN_STATUSES)})",
            (role, *run_status.EXECUTING_RUN_STATUSES),
        ).fetchone():
            _rec(s, "defer", "role_busy")
            continue
        # 运行时环境门禁：不可用组合不派发。检查读金丝雀缓存，缓存缺失/键变化时
        # 才真实跑一次（有模型成本）；失败保持 pending，并给出可操作原因。
        from . import sandbox as sandbox_service
        ready, reason = sandbox_service.runtime_dispatch_guard(
            conn, role_slug=role, task=dict(task) if task else None)
        if not ready:
            if str(s.get("failure_reason") or "") != reason:
                workflow_state.update_step_fields(
                    conn, wid, s["step_id"], {"failure_reason": reason},
                    from_statuses=("pending",))
            _emit_dispatch_deferred_once(
                conn, wf, s, role,
                {"role": role, "reason": "runtime_unavailable",
                 "detail": reason})
            _rec(s, "defer", "runtime_unavailable")
            continue
        if task:
            from . import governance
            try:
                governance.check_claim_allowed(conn, dict(task), role)
            except ConflictError as exc:
                facts = getattr(exc, "facts", None)
                deferred = {"role": role, "reason": "governance_denied",
                            "detail": str(exc), "blocked_by": "governance",
                            "claim_denial": facts}
                step_less = int((facts or {}).get("step_less_active") or 0)
                if step_less:
                    deferred["step_less_occupants"] = step_less
                    deferred["detail"] = (
                        f"{deferred['detail']}；因无步骤 run 占满名额"
                        f"（{step_less} 个）")
                _emit_dispatch_deferred_once(conn, wf, s, role, deferred)
                pool = str((facts or {}).get("pool") or "")
                _rec(s, "defer", "runtime_busy" if pool in ("runtime", "system")
                     else "governance_denied")
                continue
            from . import dispatch_policy
            decision = dispatch_policy.guard(
                conn, dict(task), role, now=now_iso(),
                surface="workflow_step", audit=True, audit_allow=False)
            if dispatch_policy.should_block(decision):
                facts = {k: v for k, v in decision.as_dict().items()
                         if k != "observed_at"}
                blocked_reason = decision.outcome
                if (decision.outcome == dispatch_policy.OUTCOME_CIRCUIT_OPEN
                        and decision.scope == dispatch_policy.SCOPE_TASK_ROLE):
                    blocked_reason = "task_circuit_open"
                _emit_dispatch_deferred_once(
                    conn, wf, s, role,
                    {"role": role, "reason": blocked_reason,
                     "scope": decision.scope, "detail": decision.reason,
                     "runtime_id": decision.runtime_id,
                     "backoff_until": decision.backoff_until,
                     "dispatch_policy": facts})
                _rec(s, "defer", blocked_reason)
                continue
        # #504 read-only Context Preflight: do not lease or create a run when
        # the canonical packet would deterministically fail on missing input.
        from . import context_preflight
        pf = context_preflight.preflight_slice(
            conn, workflow_id=wid,
            slice_id=str(s.get("slice_id") or s["step_id"]),
            task_id=str(wf["task_id"]), role_slug=role)
        if context_preflight.should_intercept(pf):
            _rec(s, "defer", "context_preflight_missing",
                 missing_blocks=list(pf.get("missing_blocks") or []),
                 fallback_origin=pf.get("fallback_origin"))
            continue
        try:
            lease = leases.acquire(
                conn, "step", f"{wid}:{s['step_id']}", holder_type="role",
                holder=role, meta={"task_id": wf["task_id"], "workflow_id": wid,
                                   "step_id": s["step_id"]})
        except ConflictError:
            _rec(s, "defer", "lease_held")
            continue
        now = now_iso()
        claimed = workflow_state.transition_step(
            conn, wid, s["step_id"], "running", from_statuses=("pending",),
            fields={"run_id": None, "started_at": now, "ended_at": None,
                    "summary": None, "failure_reason": None,
                    "next_retry_at": None, "lease_id": lease["id"],
                    "fence_token": int(lease["fence"])}, now=now)
        if not claimed:
            leases.release(conn, lease["id"], owner=role,
                           fence=lease.get("fence"), ignore_inactive=True)
            _rec(s, "defer", "race")
            continue
        try:
            from . import step_failure
            step_failure.resolve(
                conn, workflow_id=wid, step_id=s["step_id"],
                by="system", note="step_dispatched", now=now)
        except Exception:  # noqa: BLE001 —— card close must not block dispatch
            pass
        prompt = step_prompt(wf, s, dict(task) if task else None)
        run_id = None
        try:
            if starter is not None:
                run = starter(role, wf["task_id"], prompt, s)
                run_id = (run or {}).get("id")
        except BaseException:
            step_recovery.requeue_step(
                conn, wid, s["step_id"],
                cause=step_recovery.DISPATCH_ABORTED)
            conn.commit()
            raise
        if run_id:
            workflow_state.bind_step_run(conn, wid, s["step_id"], run_id)
            leases.bind_run(
                conn, lease["id"], run_id, owner=role,
                fence=int(lease["fence"]))
        # #368: the technical-failure note was rendered into this run's cold CIC
        # by ``step_prompt``; consume it so later retries do not replay it.
        if str(s.get("failure_note") or "").strip():
            workflow_state.update_step_fields(
                conn, wid, s["step_id"], {"failure_note": None},
                from_statuses=("running",))
        _step_activity(
            conn, wf["task_id"], role, s, "running",
            extra={"rework_count": int(s.get("rework_count") or 0),
                   "fence": int(lease["fence"])}
            if int(s.get("rework_count") or 0) else {"fence": int(lease["fence"])},
        )
        started.append(s["step_id"])
        _rec(s, "dispatch", "ready")
    conn.commit()
    _finalize_if_done(conn, wid)
    wf = get_workflow(conn, wid)
    all_done = wf is not None and wf["status"] == "done"
    return {"started": started, "waiting_human": waiting_human, "done": all_done}


def resume_runs_for_task(conn: sqlite3.Connection, task_id: str) -> list[dict]:
    """重开任务后需要立即唤醒的步骤 run。

    包含 suspended，以及常驻会话仍标记 running 但可能已空闲的 run；
    调用方需进一步检查进程 busy 状态，避免打断正在工作的角色。
    """
    rows = conn.execute(
        """SELECT s.run_id, s.step_id, s.role_slug, w.id AS workflow_id,
                  r.status AS run_status, r.native_session_id
             FROM workflows w
             JOIN workflow_steps s ON s.workflow_id = w.id
             JOIN runs r ON r.id = s.run_id
            WHERE w.task_id=? AND w.status='running' AND s.status='running'
              AND (r.status='suspended'
                   OR (r.status='running' AND r.native_session_id LIKE 'rs:%'))""",
        (task_id,)).fetchall()
    return [dict(r) for r in rows]


def renew_step_lease_for_run(conn: sqlite3.Connection, run_id: str | None,
                             ttl_seconds: float | None = None) -> bool:
    """任务心跳顺带续租当前步骤 lease；run/step 不匹配或已非 running 时不动。"""
    if not run_id:
        return False
    row = conn.execute(
        "SELECT workflow_id, step_id FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or not row["workflow_id"] or not row["step_id"]:
        return False
    from . import canonical_steps
    step = canonical_steps.get_step_row(
        conn, str(row["workflow_id"]), str(row["step_id"]))
    if step is None or step.get("status") != "running" \
            or str(step.get("run_id") or "") != str(run_id):
        return False
    try:
        leases.renew(
            conn, step.get("lease_id"), ttl_seconds=ttl_seconds,
            owner=step.get("role_slug"), run_id=run_id,
            fence=step.get("fence_token"))
    except ConflictError:
        return False
    return True


def _slice_execute_scope_paths(conn: sqlite3.Connection, wf: dict,
                               step: dict) -> list[str]:
    """本切片 execute 可修改的路径：运行期切片取 plan 的 scope_paths；静态切片取自身。"""
    paths: list[str] = []
    source = step.get("source_step_id")
    slice_key = step.get("cycle_key")
    if source:
        row = conn.execute(
            "SELECT plan_json FROM workflow_steps WHERE workflow_id=? AND step_id=?",
            (wf["id"], source)).fetchone()
        if row is not None and row["plan_json"]:
            plan = jloads(row["plan_json"], {})
            for raw_slice in plan.get("slices") or []:
                if (isinstance(raw_slice, dict)
                        and str(raw_slice.get("id")) == str(slice_key)):
                    paths.extend(str(p) for p in raw_slice.get("scope_paths") or [])
                    break
    paths.extend(str(p) for p in step.get("scope_paths") or [])
    return paths


def _is_dependency_path(path: str) -> bool:
    from . import env_integrity
    return env_integrity.is_dependency_file(path)


def _slice_lock_for_step(conn: sqlite3.Connection, wid: str,
                         step: dict) -> dict | None:
    """同一 slice 的 scope 步骤持久化的锁定集合。"""
    slice_key = _step_cycle(step)
    if not slice_key:
        return None
    row = conn.execute(
        "SELECT slice_lock_json FROM workflow_steps WHERE workflow_id=? "
        f"AND cycle_key=?AND step_id LIKE '%.scope' "
        "AND slice_lock_json IS NOT NULL ORDER BY rowid LIMIT 1",
        (wid, slice_key)).fetchone()
    if row is None or not row["slice_lock_json"]:
        return None
    return jloads(row["slice_lock_json"], {}) or None


def _slice_final_verify(conn: sqlite3.Connection, wid: str, step: dict) -> bool:
    """本步骤是否是切片 decide 之前的最终验证门（verify / verify2）。

    绿跑必须覆盖 decide 将要判定的代码状态；fix 之后的 verify2 才是最终门，
    light 强度没有 fix/verify2 时 decide 直接依赖 verify。
    """
    slice_key = _step_cycle(step)
    if not slice_key or step.get("kind") == "decision":
        return False
    row = conn.execute(
        "SELECT depends_on_json FROM workflow_steps WHERE workflow_id=? "
        f"AND cycle_key=?AND kind='decision' "
        "ORDER BY rowid LIMIT 1",
        (wid, slice_key)).fetchone()
    if row is None:
        return False
    return step["step_id"] in set(jloads(row["depends_on_json"], []))


def _pending_green_checks(conn: sqlite3.Connection, wf: dict,
                          step: dict) -> list[str]:
    """本切片仍未终态的绿跑作业。

    decide 必须在绿跑终态后才派发：queued/running 在判定链里映射为 unknown，
    提前派发会让 decide 卡在 verdict_unknown 且不会自动重派。
    """
    slice_key = _step_cycle(step)
    if not slice_key:
        return []
    rows = conn.execute(
        "SELECT id, spec_json FROM sandbox_jobs WHERE task_id=? AND kind='check' "
        "AND status IN ('queued','running','waiting_approval')",
        (str(wf["task_id"]),)).fetchall()
    pending: list[str] = []
    for row in rows:
        spec = jloads(row["spec_json"] or "{}", {})
        ref = spec.get("green_ref") if isinstance(spec, dict) else None
        if not isinstance(ref, dict):
            continue
        if (str(ref.get("workflow_id") or "") == str(wf["id"])
                and str(ref.get("slice_key") or "") == slice_key):
            pending.append(str(row["id"]))
    return pending


def _maybe_create_green_checks(conn: sqlite3.Connection, wf: dict,
                               step: dict, role: str | None,
                               commit: bool = True) -> None:
    """切片最终验证门提交后，由引擎在 final 代码上重跑锁定检查。"""
    if not _slice_final_verify(conn, wf["id"], step):
        return
    from . import lock_set
    from . import sandbox as sandbox_service
    slice_key = _step_cycle(step)
    found = lock_set.for_slice(conn, wf["id"], slice_key)
    if found is None:
        return
    lock, scope_step_id = found
    row = conn.execute(
        "SELECT slice_spec_json FROM workflow_steps WHERE workflow_id=? AND step_id=?",
        (wf["id"], scope_step_id)).fetchone()
    if row is None or not row["slice_spec_json"]:
        return
    spec = jloads(row["slice_spec_json"], {})
    if not isinstance(spec, dict) or not spec:
        return
    sandbox_service.create_slice_green_checks(
        conn, task_id=str(wf["task_id"]), workflow_id=wf["id"],
        slice_key=slice_key, scope_step_id=scope_step_id, spec=spec,
        lock=lock, run_id=step.get("run_id"), actor_role=role, commit=commit)


def _submit_prepare_fingerprint(step: dict) -> tuple:
    """提交准备所依赖的步骤字段指纹；锁内发现变化则重新准备。"""
    return (
        jdumps(step.get("artifact") or None),
        _step_cycle(step),
        jdumps(step.get("slice_spec") or None),
        jdumps(step.get("slice_replan") or None),
        str(step.get("source_step_id") or ""),
        bool(step.get("gate")),
    )


def _compute_submit_artifacts(conn: sqlite3.Connection, wf: dict, step: dict,
                              task_row, *, role: str,
                              changed_paths: list | None,
                              slice_spec: dict | None) -> dict:
    """提交的只读准备：git/文件系统校验、切片解析与 numstat。

    只读取 DB / 外部仓库 / 工作区，不写任何状态。切片的解析类错误先捕获为
    ``slice_error``，由调用方在锁内、与旧实现相同的顺序抛出。真正依赖当前
    状态（步骤状态、租约、路径占用）的守卫仍在 ``_submit_step_locked`` 内
    重新检查，因此并发与失败语义不变。
    """
    task = dict(task_row) if task_row else {}
    artifact_spec = step.get("artifact")
    artifact_verify = None
    artifact_evidence: list = []
    if artifact_spec:
        from . import artifact_gate
        artifact_verify = artifact_gate.verify_spec(artifact_spec, task=task)
        artifact_evidence = [artifact_gate.evidence_entry(artifact_verify)]
    parsed_spec = None
    slice_spec_json = None
    slice_error: ConflictError | None = None
    replan = step.get("slice_replan") or {}
    step_id = str(step.get("step_id") or "")
    if slice_spec is not None:
        if not _step_cycle(step) or not step_id.endswith(".scope"):
            slice_error = ConflictError(
                "slice_spec is only accepted when submitting a slice scope step")
        else:
            from . import slice_spec as slice_spec_service
            try:
                parsed_spec = slice_spec_service.parse_slice_spec(slice_spec)
            except slice_spec_service.SliceSpecError as exc:
                slice_error = ConflictError(f"slice_spec_invalid: {exc}")
                slice_error.__cause__ = exc
            if parsed_spec is not None:
                # 锁定前校验：command 未声明断言失败退出码的 spec 不可锁定。
                violations = slice_spec_service.lock_violations(parsed_spec)
                if violations:
                    slice_error = ConflictError(
                        f"slice_spec_unlockable: {violations[0]}")
            if parsed_spec is not None and slice_error is None:
                # replan 后重新提交的 spec 不得偷偷弱化：对比上次批准的基线
                # spec，任何新增弱化仍需人工批准或附新的引擎红证据。
                baseline = (
                    replan.get("baseline_spec")
                    if isinstance(replan, dict) else None)
                if isinstance(baseline, dict) and baseline:
                    changes = slice_spec_service.weakening_diff(
                        baseline, parsed_spec,
                        red_evidence=replan.get("red_evidence_checks") or [])
                    if changes:
                        detail = ", ".join(
                            f"{c['id']}:{c['type']}" for c in changes)
                        slice_error = ConflictError(
                            "replan_weakening_requires_human: " + detail)
            if parsed_spec is not None and slice_error is None:
                slice_spec_json = jdumps(parsed_spec)
    elif replan:
        # replan 必须重跑红校验：scope 重新提交时必须带新的切片 spec。
        slice_error = ConflictError(
            "slice_spec_required: resubmit the slice spec after a replan "
            "so red checks are re-run")
    elif (step.get("source_step_id")
          and _step_cycle(step)
          and step_id.endswith(".scope")):
        # 运行期动态切片的 scope 必须带结构化 spec，否则会绕过锁定、红跑与
        # decide 逐项判定。存量静态切片（无 source_step_id）保持 legacy 路径。
        slice_error = ConflictError(
            "slice_spec_required: a runtime slice scope step must submit "
            "a slice spec so red checks, lock and verdicts apply")
    changed = [leases.normalize_path(p) for p in (changed_paths or [])]
    # v1.62 #13：提交时记录本次改动的 git numstat（不信任自报数量）。
    from . import run_caps
    diff_stats = run_caps.collect_numstat(
        conn, wf["task_id"], role, changed, run_id=step.get("run_id"),
        base_branch=(task_row["base_branch"] if task_row else None))
    return {
        "fingerprint": _submit_prepare_fingerprint(step),
        "artifact_verify": artifact_verify,
        "artifact_evidence": artifact_evidence,
        "parsed_spec": parsed_spec,
        "slice_spec_json": slice_spec_json,
        "slice_error": slice_error,
        "changed": changed,
        "diff_stats": diff_stats,
    }


def _derive_run_worktree_git_sha(conn: sqlite3.Connection,
                                 run_id: str | None) -> str | None:
    """Return the immutable HEAD commit of a run worktree (source=git)."""
    if not run_id:
        return None
    row = conn.execute(
        "SELECT worktree_path FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or not row["worktree_path"]:
        return None
    import subprocess
    try:
        out = subprocess.run(
            ["git", "-C", str(row["worktree_path"]), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = str(out.stdout or "").strip()
    if out.returncode != 0 or not sha:
        return None
    return sha


def submit_step(conn: sqlite3.Connection, wid: str, step_id: str, role: str,
                summary: str | None, run_id: str | None = None,
                evidence: list | None = None,
                changed_paths: list | None = None,
                slice_spec: dict | None = None,
                candidate_version_ref: str | None = None) -> dict:
    """角色提交当前步骤（anvil step submit）。gate 步骤进入人工审核。

    只读准备（git/产物/slice/numstat 等）在全局生命周期锁之外完成，锁内只做
    状态守卫与短写事务，从而缩小临界区；并发语义由锁内重新检查 + CAS 保证。
    """
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    prepared = None
    # 仅在明显可提交时做准备；其它状态仍由锁内守卫返回规范错误。
    if (getattr(config, "WORKFLOW_LOCK_PREPARE_OUTSIDE", True)
            and wf is not None and wf.get("status") == "running"):
        step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
        if step is not None and step.get("status") == "running":
            task_row = conn.execute(
                "SELECT * FROM tasks WHERE id=?", (wf["task_id"],)).fetchone()
            prepared = _compute_submit_artifacts(
                conn, wf, step, task_row, role=role,
                changed_paths=changed_paths, slice_spec=slice_spec)
    # 与 decide/review/terminate 共用 task 生命周期锁：提交与决策/终止不能并发
    # 把 approved 覆盖回 submitted，也不能在 terminated workflow 上写提交。
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0,
            operation="submit_step"):
        return _submit_step_locked(
            conn, wid, step_id, role, summary, run_id, evidence, changed_paths,
            slice_spec, prepared=prepared,
            candidate_version_ref=candidate_version_ref)


def _submit_step_locked(conn: sqlite3.Connection, wid: str, step_id: str, role: str,
                        summary: str | None, run_id: str | None = None,
                        evidence: list | None = None,
                        changed_paths: list | None = None,
                        slice_spec: dict | None = None,
                        prepared: dict | None = None,
                        candidate_version_ref: str | None = None) -> dict:
    from . import run_caps
    from . import runs as runs_service

    wf = get_workflow(conn, wid)
    if wf is None:
        raise LookupError(wid)
    if wf.get("status") != "running":
        raise ConflictError(
            f"workflow {wid} is {wf.get('status')}; cannot submit a step")
    step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
    if step is None:
        raise LookupError(step_id)
    blocked = slice_decisions.blocked_for_slice(conn, wid, step_id)
    if blocked:
        raise ConflictError(blocked)
    _assert_current_run(step, run_id)
    _assert_delegations_done(conn, wf, step_id)
    leases.assert_step(conn, step, run_id)
    if step["role_slug"] != role:
        raise ConflictError(f"step {step_id} belongs to {step['role_slug']}, not {role}")
    if step["status"] != "running":
        raise ConflictError(f"step {step_id} is {step['status']}, expected running")
    if step.get("kind") == "decision":
        raise ConflictError(
            f"step {step_id} is a decision step; use `anvil step decide`")
    if step.get("kind") == "plan_slices":
        raise ConflictError(
            f"step {step_id} is a plan_slices step; use `anvil step plan`")
    # 证据 seam：契约步骤逐项校验 requirement；evidence_required 步骤严格
    # 解析（可访问性/sha256），缺失时从当前 run 的 worktree、沙箱产物、显式
    # 交付件与已有 packet 回填；非必需步骤保留既有的声明式证据契约。
    from . import evidence as evidence_service
    from . import evidence_contract
    from . import deliverables as deliverables_service

    effective_run_id = run_id or step.get("run_id")
    contract = evidence_contract.runtime_slice_contract(conn, wid, step_id)
    if contract and contract.get("missing_structured"):
        raise ConflictError(
            f"evidence_contract_missing: slice {step_id} has no structured "
            "evidence/verification contract in an approved contract workflow; "
            "replan or revise the workflow so the contract is declared")
    contract_reqs = list((contract or {}).get("requirements") or [])
    contract_policy = (contract or {}).get("candidate_policy")
    requires_evidence = bool(step.get("evidence_required")) or bool(contract_reqs)
    if evidence is not None and requires_evidence:
        try:
            normalized = evidence_service.resolve(
                conn, evidence, task_id=wf["task_id"],
                run_id=effective_run_id).as_entries()
        except evidence_service.EvidenceResolutionError as exc:
            raise reviews.EvidenceError(f"{exc.code}: {exc.message}") from exc
    elif evidence is not None:
        try:
            normalized = reviews.normalize_evidence(
                evidence, origin="step", source_step_id=step_id)
        except reviews.EvidenceError as exc:
            raise ConflictError(f"evidence_invalid: {exc}")
    else:
        normalized = []
    if requires_evidence and not normalized:
        candidates = evidence_service.autofill(
            conn, task_id=wf["task_id"], step_id=step_id,
            run_id=effective_run_id)
        normalized = evidence_service.resolve_best_effort(
            conn, candidates, task_id=wf["task_id"],
            run_id=effective_run_id).as_entries()

    # #503: per-requirement validation + contract deliverables fingerprint.
    contract_deliverable_refs: list[str] = []
    for req in contract_reqs:
        for ref in req.get("deliverables") or []:
            if str(ref) not in contract_deliverable_refs:
                contract_deliverable_refs.append(str(ref))
    for ref in (contract or {}).get("step_deliverables") or []:
        if str(ref) not in contract_deliverable_refs:
            contract_deliverable_refs.append(str(ref))
    deliverable_states: dict[str, dict] = {}
    for ref in contract_deliverable_refs:
        deliverable_states[ref] = (
            deliverables_service.resolve_contract_deliverable(
                conn, wf["task_id"], ref, run_id=effective_run_id))
    if contract_reqs:
        violations = evidence_contract.evaluate_requirement_coverage(
            contract_reqs, normalized, deliverable_states)
        if violations:
            raise ConflictError(
                evidence_contract.format_contract_missing_error(
                    step_id, violations, contract_reqs))
    elif step.get("evidence_required") and not normalized:
        raise ConflictError(
            f"evidence_missing: step {step_id} requires evidence; provide a JSON "
            "array like [{\"kind\":\"file|artifact|job|url\",\"ref\":\"...\","
            "\"sha256\":\"...\"}] pointing at a run worktree file, sandbox job "
            "artifact, or task deliverable, or produce an artifact for autofill")

    # #503: candidate policy — explicit immutable ref wins; otherwise derive a
    # real artifact:/manifest: digest from deliverables/evidence and register it
    # in this submit transaction. Fail closed when nothing immutable exists.
    from . import evidence_release
    candidate_spec: dict | None = None
    explicit_ref = str(candidate_version_ref or "").strip()
    allowed_candidate_kinds = list(
        (contract_policy or {}).get("allowed_kinds") or [])
    if explicit_ref:
        if ":" not in explicit_ref:
            raise ConflictError(
                "candidate_version_ref_invalid: use git:<sha>, "
                "artifact:<digest> or manifest:<sha256>")
        explicit_kind = explicit_ref.split(":", 1)[0]
        if allowed_candidate_kinds and explicit_kind not in allowed_candidate_kinds:
            raise ConflictError(
                f"candidate_kind_not_allowed: {explicit_kind or explicit_ref!r} "
                f"is not in candidate_policy.allowed_kinds "
                f"{allowed_candidate_kinds}")
        evidence_release.parse_candidate_ref(explicit_kind, explicit_ref)
        candidate_spec = {"mode": "explicit", "ref": explicit_ref}
    elif isinstance(contract_policy, dict) and bool(
            contract_policy.get("required", True)):
        artifacts: list[dict] = []
        seen_artifacts: set[tuple[str, str]] = set()

        def _add_artifact(kind: str, ref: str, digest: str | None) -> None:
            if not digest or not ref:
                return
            key = (str(ref), str(digest))
            if key in seen_artifacts:
                return
            seen_artifacts.add(key)
            artifacts.append({
                "kind": str(kind or "file"), "ref": str(ref),
                "digest": str(digest),
            })

        for ref in contract_deliverable_refs:
            state = deliverable_states.get(ref) or {}
            if state.get("exists") and state.get("digest"):
                _add_artifact(state.get("kind") or "file", ref,
                              state.get("digest"))
        for entry in normalized:
            if not isinstance(entry, dict):
                continue
            digest = entry.get("sha256") or entry.get("digest")
            if not digest:
                continue
            ref = str(entry.get("ref") or entry.get("path") or "")
            _add_artifact(str(entry.get("kind") or "file"), ref, str(digest))

        allowed = allowed_candidate_kinds or list(
            evidence_release.CANDIDATE_KINDS)
        source = str(contract_policy.get("source") or "")
        preferred = str(contract_policy.get("preferred_kind") or "")
        if not artifacts and source == "git" and "git" in allowed:
            git_sha = _derive_run_worktree_git_sha(conn, effective_run_id)
            if git_sha:
                candidate_spec = {
                    "mode": "derived", "kind": "git",
                    "ref": f"git:{git_sha}", "digest": None,
                    "manifest_digest": None, "artifacts": [],
                }
        if candidate_spec is None:
            force_manifest = (
                source == "findings_report"
                or (preferred == "manifest" and len(artifacts) != 1))
            if len(artifacts) == 1 and not force_manifest and "artifact" in allowed:
                item = artifacts[0]
                digest = str(item["digest"])
                if digest.startswith("sha256:"):
                    digest = digest[len("sha256:"):]
                candidate_spec = {
                    "mode": "derived", "kind": "artifact",
                    "ref": f"artifact:{digest}", "digest": digest,
                    "manifest_digest": None, "artifacts": artifacts,
                }
            elif artifacts and "manifest" in allowed:
                sorted_items = sorted(
                    artifacts, key=lambda item: (item["ref"], item["digest"]))
                canonical = json.dumps(
                    sorted_items, sort_keys=True, ensure_ascii=False)
                manifest_digest = __import__("hashlib").sha256(
                    canonical.encode("utf-8")).hexdigest()
                candidate_spec = {
                    "mode": "derived", "kind": "manifest",
                    "ref": f"manifest:{manifest_digest}", "digest": None,
                    "manifest_digest": manifest_digest,
                    "artifacts": sorted_items,
                }
            elif not artifacts:
                raise ConflictError(
                    "candidate_version_derivation_failed: step "
                    f"{step_id} requires an immutable candidate per "
                    "candidate_policy but no real deliverable/evidence digest "
                    "is available; submit real file/artifact deliverables or "
                    "an explicit artifact:<digest>/manifest:<sha256>/git:<sha>")
            else:
                derived = "artifact" if len(artifacts) == 1 else "manifest"
                raise ConflictError(
                    f"candidate_kind_not_allowed: derived candidate kind "
                    f"{derived!r} is not in candidate_policy.allowed_kinds "
                    f"{allowed}")
    # #33 产物落盘门禁：设计/契约步骤按共享分支校验 branch/commit/文件指纹。
    # 提交前完成校验（失败即不落库），门步骤记录证据后进入人工审核再复验。
    task_row = conn.execute(
        "SELECT * FROM tasks WHERE id=?", (wf["task_id"],)).fetchone()
    # 只读准备通常已在锁外完成；若锁内发现依赖字段已被并发改写则就地重算。
    if (prepared is not None
            and prepared.get("fingerprint") != _submit_prepare_fingerprint(step)):
        prepared = None
    if prepared is None:
        prepared = _compute_submit_artifacts(
            conn, wf, step, task_row, role=role,
            changed_paths=changed_paths, slice_spec=slice_spec)
    artifact_spec = step.get("artifact")
    artifact_verify = prepared["artifact_verify"]
    artifact_evidence = prepared["artifact_evidence"]
    if artifact_spec and not step["gate"] and not artifact_verify["ok"]:
        from . import artifact_gate
        raise ConflictError(artifact_gate.failure_message(artifact_verify))
    # 切片解析/锁定错误在旧实现中的位置抛出，保持失败顺序一致。
    slice_error = prepared["slice_error"]
    if slice_error is not None:
        raise slice_error
    parsed_spec = prepared["parsed_spec"]
    slice_spec_json = prepared["slice_spec_json"]
    # scope 锁定时固定锁定集合并校验与 execute scope_paths 不相交；冲突不落库。
    # 该步骤会写 base 快照（文件系统），必须在全局锁内完成，不能移到锁外准备。
    slice_lock_json = None
    if parsed_spec is not None:
        from . import lock_set as lock_set_service
        workspace = config.TASK_WORKSPACES_DIR / str(wf["task_id"])
        execute_paths = _slice_execute_scope_paths(conn, wf, step)
        base_snapshot = (workspace / ".anvil" / "slice-base"
                         / _step_cycle(step))
        try:
            lock = lock_set_service.build(
                workspace, parsed_spec, execute_paths=execute_paths,
                base_snapshot=base_snapshot)
        except lock_set_service.LockConflict as exc:
            raise ConflictError(f"lock_scope_conflict: {exc}") from exc
        # manual 占比在 scope 锁定重算；超过 30% 时该片 decide authority 切 human。
        from . import slice_verdicts
        manual = slice_verdicts.manual_ratio(parsed_spec)
        lock["manual"] = manual
        if manual["authority"] == "human":
            workflow_state.set_slice_decision_authority(
                conn, wid, _step_cycle(step), "human")
        slice_lock_json = jdumps(lock)
    changed = prepared["changed"]
    if changed:
        conflicts = leases.check_paths(conn, wf["task_id"], changed, holder=role)
        if conflicts:
            raise ConflictError(f"path_conflict: {conflicts[0]}")
        scope = step.get("scope_paths") or []
        outside = [p for p in changed
                   if scope and not any(fnmatch(p, pattern) for pattern in scope)]
        if outside:
            raise ConflictError(f"scope_violation: {outside[0]} is outside step scope")
        # execute / fix 不得修改锁定集合：测试文件、运行器配置、stub 签名、
        # 检查目录内新增文件。scope 自身正在写这些文件，跳过。
        if not step_id.endswith(".scope"):
            lock = _slice_lock_for_step(conn, wid, step)
            if lock:
                from . import lock_set as lock_set_service
                workspace = config.TASK_WORKSPACES_DIR / str(wf["task_id"])
                try:
                    lock_set_service.enforce_changes(lock, workspace, changed)
                except lock_set_service.LockConflict as exc:
                    raise ConflictError(f"lock_violation: {exc}") from exc
    diff_stats = prepared["diff_stats"]
    now = now_iso()
    # v1.8x #226: bind the submitted artifact to an immutable candidate. A
    # mutable path/branch is rejected here, before any state is written.
    candidate_id = None
    if candidate_spec:
        from . import evidence_release
        if candidate_spec.get("mode") == "explicit":
            candidate = evidence_release.register_candidate_ref(
                conn, wid, candidate_spec["ref"], slice_id=step_id,
                created_by=role, now=now, commit=False)
        else:
            candidate = evidence_release.register_candidate(
                conn, wid, kind=candidate_spec["kind"],
                ref=candidate_spec["ref"], digest=candidate_spec.get("digest"),
                manifest_digest=candidate_spec.get("manifest_digest"),
                artifacts=candidate_spec.get("artifacts") or [],
                slice_id=step_id, created_by=role, now=now, commit=False)
        candidate_id = candidate["candidate_version_id"]
    # CAS：只有仍处于 running 的步骤才能提交，避免与 fail/terminate/rework 竞态
    # 把已结束步骤写回 submitted（形成 orphan run / 重复 packet）。
    submitted = workflow_state.transition_step(
        conn, wid, step_id, "submitted", from_statuses=("running",),
        fields={"summary": summary,
                "evidence_json": jdumps(normalized or step.get("evidence") or []),
                "diff_stats_json": jdumps(diff_stats),
                **({"candidate_version_id": candidate_id}
                   if candidate_id else {})},
        expressions=(
            ("artifact_verify_json=COALESCE(?, artifact_verify_json)",
             (jdumps(artifact_verify) if artifact_verify is not None else None,)),
            ("slice_spec_json=COALESCE(?, slice_spec_json)", (slice_spec_json,)),
            ("slice_lock_json=COALESCE(?, slice_lock_json)", (slice_lock_json,)),
        ),
        now=now,
    )
    if not submitted:
        raise ConflictError(
            f"step {step_id} state changed while submitting; refresh and retry")
    # 交付契约：步骤声明的交付件在同一事务内物化（幂等）。
    from . import deliverables as deliverables_service
    deliverables_service.materialize_declared(
        conn, wf["task_id"], step, created_by=role)
    if contract_deliverable_refs:
        deliverables_service.materialize_contract_deliverables(
            conn, wf["task_id"], step_id, contract_deliverable_refs,
            created_by=role, run_id=effective_run_id)
    # v1.8x #213 shadow: agent evidence is input only; old evidence field remains authoritative.
    from ..db.v18x_evidence import shadow_agent_evidence
    shadow_agent_evidence(
        conn, task_id=wf["task_id"], workflow_id=wid, slice_id=step_id,
        run_id=step["run_id"], attempt_id=step["run_id"],
        candidate_version_id=candidate_id,
        payload=normalized or step.get("evidence") or [],
        submitted_at=now,
    )
    if step["run_id"]:
        runs_service.set_status(
            conn, step["run_id"], "completed", ended_at=now,
            from_statuses=("created", "projecting", "running", "suspended"))
    try:
        from . import context_fit_remediation
        context_fit_remediation.note_succeeded(
            conn, workflow_id=wid, wf=wf, step=step, now=now)
    except Exception:  # noqa: BLE001 — success audit is best-effort
        pass
    if step["gate"]:
        # 审核门条目由收件箱聚合（kind=gate），这里只记时间线，不重复发 mention
        _step_activity(conn, wf["task_id"], role, step, "submitted", summary)
        workflow_state.touch_workflow(conn, wid, now=now)
        # 运行期可能已生成过空包；提交时必须用最终证据强制刷新。
        packet_evidence = list(normalized or step.get("evidence") or [])
        packet_evidence.extend(artifact_evidence)
        reviews.ensure_packet(conn, wf, {
            **step, "summary": summary, "evidence": packet_evidence,
            "artifact_verification": artifact_verify,
            "diff_stats": diff_stats, "status": "submitted"},
            created_by=role, force=True)
    else:
        workflow_state.transition_step(
            conn, wid, step_id, "approved", from_statuses=("submitted",),
            fields={"ended_at": now}, now=now)
        _step_activity(conn, wf["task_id"], role, step, "approved", summary)
        try:
            from . import evidence_remediation
            evidence_remediation.on_step_approved(
                conn, wid, step_id, now=now)
        except Exception:  # noqa: BLE001 — completion audit is best effort
            pass
    # 运行上限超限：升级人工（收件箱 + 评审包 risk），不硬失败、不阻塞推进。
    cap_report = run_caps.evaluate(conn, wf, {**step, "diff_stats": diff_stats})
    run_caps.escalate(conn, wf, {**step, "diff_stats": diff_stats}, cap_report)
    leases.release(
        conn, step.get("lease_id"), commit=False,
        owner=role, run_id=effective_run_id,
        fence=step.get("fence_token"))
    # 提交与随之产生的检查作业必须在同一事务里：配额不足等失败时整体回滚，
    # 不留下「步骤已提交、作业只建了一半」的状态。作业创建使用 commit=False。
    if parsed_spec is not None:
        # 引擎在 base 上按切片 spec 的 test 项创建红跑作业；证据只由引擎写入。
        from . import sandbox as sandbox_service
        sandbox_service.create_slice_checks(
            conn, task_id=wf["task_id"], step_id=step_id,
            slice_key=_step_cycle(step), spec=parsed_spec,
            workflow_id=wid, run_id=step.get("run_id"), actor_role=role,
            actor_is_human=False, commit=False)
    elif (_step_cycle(step)
          and any(_is_dependency_path(p) for p in changed)):
        # 执行/修复改动了依赖声明：记录 delta；测试闭包变化升级人工。
        from . import sandbox as sandbox_service
        sandbox_service.evaluate_dependencies(
            conn, task_id=wf["task_id"], workflow_id=wid,
            slice_key=_step_cycle(step), actor_role=role,
            commit=False)
    # 最终验证门提交：引擎在 final 代码上重跑锁定检查（绿跑）。
    _maybe_create_green_checks(conn, wf, step, role, commit=False)
    conn.commit()
    if not step["gate"]:
        # 提交即通过：slice 完成，压缩本 cycle 的进度供后续 slice 种子化。
        record_slice_completion(conn, wf, step, role)
    _finalize_if_done(conn, wid)
    return get_workflow(conn, wid)  # type: ignore[return-value]


def retry_step(conn: sqlite3.Connection, wid: str, step_id: str) -> dict:
    """人工重试失败/驳回的步骤：重置为 pending，等待调度。"""
    wf = get_workflow(conn, wid)
    task_id = wf["task_id"] if wf else None
    state: dict = {"changed": False}
    with workflow_lifecycle_lock(
            conn, task_id, required=True, wait_seconds=2.0):
        result = _retry_step_locked(conn, wid, step_id, state=state)
    # A human retry is a manual override: clear the (task, role) transient
    # circuit for the retried step so the requeued step can actually dispatch
    # instead of staying blocked behind old consecutive failures.
    if state.get("changed"):
        try:
            step = next((s for s in (get_workflow(conn, wid) or {}).get("steps") or []
                         if s["step_id"] == step_id), None)
            role = (step or {}).get("role_slug")
            if task_id and role:
                step_recovery.clear_dispatch_circuit(
                    conn, task_id=str(task_id), role=str(role), actor="human",
                    reason="step_retry", now=now_iso())
        except Exception:  # noqa: BLE001 — retry must not fail because audit did
            pass
    return result


def _retry_step_locked(conn: sqlite3.Connection, wid: str, step_id: str,
                       *, state: dict | None = None) -> dict:
    conn.execute("BEGIN IMMEDIATE")
    try:
        now = now_iso()
        wf = get_workflow(conn, wid)
        if wf is None:
            raise LookupError(wid)
        step = next((s for s in wf.get("steps") or [] if s["step_id"] == step_id), None)
        if step is None:
            raise LookupError(step_id)
        # #509: terminated workflow/task targets fail explicitly before any
        # preflight/remediation/card mutation.
        from . import retry_gate
        retry_gate.validate_retry_target(conn, wid, step_id)
        pending_scheduled = (
            step["status"] == "pending"
            and (bool(step.get("next_retry_at"))
                 or str(step.get("failure_reason") or "")
                 in PROVIDER_LIMIT_FAILURE_CLASSES))
        already_clean_pending = (
            step["status"] == "pending"
            and bool(step.get("failure_reason"))
            and not step.get("next_retry_at")
            and int(step.get("recovery_count") or 0) == 0)
        # #509: read-only preflight before any human retry action. A repairable
        # deterministic missing-context gap triggers/joins automatic
        # remediation instead of queuing a doomed verify run. Runtime/quota/
        # transient failures keep the existing human retry semantics.
        if step["status"] in ("failed", "rejected", "pending"):
            triage = retry_gate.preflight_retry_action(conn, wid, step_id)
            failure_class = str(step.get("failure_reason") or "")
            runtime_failure = (
                failure_class in retry_gate.RUNTIME_RECOVERY_FAILURE_CLASSES)
            if (triage["action"] == retry_gate.ACTION_AUTO_REMEDIATION
                    and not runtime_failure):
                auto = retry_gate.run_auto_remediation(
                    conn, workflow_id=wid, step_id=step_id,
                    preflight_result=triage["preflight"], trigger="retry")
                conn.commit()
                view = get_workflow(conn, wid) or {}
                view["retried"] = False
                view["auto_remediation"] = auto
                if state is not None:
                    state["changed"] = False
                return view  # type: ignore[return-value]
        if already_clean_pending:
            # Duplicate/concurrent human retry after the step was already
            # requeued is idempotent: no second event, lease or budget reset.
            conn.commit()
            view = get_workflow(conn, wid) or {}
            view["retried"] = True
            return view  # type: ignore[return-value]
        if step["status"] not in ("failed", "rejected") and not pending_scheduled:
            raise ConflictError(
                f"step {step_id} is {step['status']}; "
                "only failed/rejected (or scheduled-backoff pending) steps "
                "can be retried")
        if step and step.get("kind") == "plan_slices":
            expanded = conn.execute(
                "SELECT 1 FROM workflow_steps WHERE workflow_id=? AND source_step_id=? "
                "LIMIT 1", (wid, step_id)).fetchone()
            if expanded:
                raise ConflictError(
                    "slice plan already expanded; create or re-dispatch the workflow "
                    "to re-slice")
        # rework 耗尽后重试 decision：同时重置 on_reject 目标，否则会拿旧产出
        # 再次决策、没有真正返工。
        if step.get("kind") == "decision" \
                and step.get("failure_reason") == "rework_exhausted":
            by_id = {s["step_id"]: s for s in wf["steps"]}
            rework_target_ids = [str(tid) for tid in (step.get("on_reject") or [])]
            for tid in rework_target_ids:
                target = by_id.get(tid) or {}
                if (target.get("status") or "") == "running":
                    raise ConflictError(
                        f"rework target {tid} is running; wait for it to finish")
            from .rework_observability import next_rework_round
            rework_round = next_rework_round(
                conn, wid, rework_target_ids,
                floor=max(
                    (int((by_id.get(tid) or {}).get("rework_round") or 0)
                     for tid in rework_target_ids), default=0))
            for tid in rework_target_ids:
                step_recovery.requeue_step(
                    conn, wid, tid, cause=step_recovery.REWORK_TARGET,
                    rework_round=rework_round, now=now)
        requeued = step_recovery.requeue_step(
            conn, wid, step_id, cause=step_recovery.HUMAN_RETRY, now=now)
        if not requeued:
            raise ConflictError(f"step {step_id} is no longer retryable")
        # #469: reopen the skipped failure closure + close the aggregate card.
        durable_recovery.on_manual_retry(conn, wf, step, now=now)
        if state is not None:
            state["changed"] = True
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    view = get_workflow(conn, wid) or {}
    view["retried"] = True
    return view  # type: ignore[return-value]


def check_step_run_restart(conn: sqlite3.Connection, wid: str, step_id: str,
                           run_id: str) -> bool:
    """校验失败 run 能否重新绑定回 workflow step；返回是否需要 rebind。

    这是“重启进程”按钮和 workflow step 状态机之间的桥：失败 run 的 step 已被
    fail_step 重置为 pending/failed，单纯把 run 改回 created 会被 scheduler 当作
    orphaned_step_run 再次回收。必须先恢复 step 的 running/lease/run_id。
    """
    wf = get_workflow(conn, wid)
    if wf is None:
        raise ConflictError(f"workflow not found: {wid}")
    if wf["status"] != "running":
        raise ConflictError(f"workflow {wid} is {wf['status']}; cannot restart its step run")
    task = conn.execute(
        "SELECT status, archived_at FROM tasks WHERE id=?", (wf["task_id"],)).fetchone()
    if task is None or task["status"] in ("done", "closed") or task["archived_at"]:
        raise ConflictError("task is terminal; cannot restart its step run")
    step = next((s for s in wf.get("steps") or [] if s["step_id"] == step_id), None)
    if step is None:
        raise ConflictError(f"step not found: {step_id}")
    status = step["status"]
    if status == "running":
        if str(step.get("run_id") or "") != str(run_id):
            raise ConflictError(
                f"step {step_id} is running with another run "
                f"({step.get('run_id')}); retry the step instead")
        return False
    if status in ("failed", "rejected", "pending"):
        other = step.get("run_id")
        if status == "pending" and other and str(other) != str(run_id):
            row = conn.execute("SELECT status FROM runs WHERE id=?", (other,)).fetchone()
            if row is not None and row["status"] not in ("completed", "failed", "abandoned"):
                raise ConflictError(
                    f"step {step_id} is already being retried by run {other}")
        return True
    raise ConflictError(
        f"step {step_id} is {status}; only running/failed/rejected/pending "
        "step runs can be restarted")


def rebind_run_to_step(conn: sqlite3.Connection, wid: str, step_id: str,
                       run_id: str) -> dict:
    """把 manual restart 的 run 重新绑定为 step 的 running run（含新 lease/fence）。"""
    if not check_step_run_restart(conn, wid, step_id, run_id):
        return get_workflow(conn, wid)  # type: ignore[return-value]
    wf = get_workflow(conn, wid)
    step = next(s for s in (wf.get("steps") or []) if s["step_id"] == step_id)
    # 重新绑定后旧 run 不再代表该步骤：清掉指向它的回切标记，避免看门狗
    # 继续把步骤当成“在等临时上下文”。
    from . import dispatch as dispatch_service
    dispatch_service.clear_inbound_context_returns(conn, step.get("run_id"))
    leases.release(
        conn, step.get("lease_id"), commit=False, ignore_inactive=True,
        owner=step.get("role_slug") or None,
        fence=step.get("fence_token"),
        run_id=step.get("run_id") or None)
    lease = leases.acquire(
        conn, "step", f"{wid}:{step_id}", holder_type="role",
        holder=step["role_slug"], run_id=run_id,
        meta={"task_id": wf["task_id"], "workflow_id": wid, "step_id": step_id},
        commit=False)
    now = now_iso()
    workflow_state.transition_step(
        conn, wid, step_id, "running",
        from_statuses=("failed", "rejected", "pending"),
        fields={"run_id": run_id, "started_at": now, "ended_at": None,
                "next_retry_at": None, "recovery_count": 0, "nudge_count": 0,
                "last_nudge_at": None, "lease_id": lease["id"],
                "fence_token": int(lease["fence"])},
        expressions=(("rework_count=CASE WHEN kind='decision' THEN 0 "
                      "ELSE rework_count END", ()),),
        now=now)
    ledger.emit(
        conn, "step.run_rebound", task_id=wf["task_id"], workflow_id=wid,
        execution_no=wf.get("execution_no"), step_id=step_id, run_id=run_id,
        actor_type="human", actor="human",
        payload={"lease_id": lease["id"], "fence": lease["fence"],
                 "prev_run_id": step.get("run_id")},
        mirror_activity=True, activity_kind="step", activity_role=step["role_slug"])
    conn.commit()
    return get_workflow(conn, wid)  # type: ignore[return-value]


def _retry_backoff_seconds(attempt: int) -> float:
    """指数退避：base, 2×base, 4×base… 上限 max。"""
    base = max(1.0, float(config.AUTO_RECOVER_BACKOFF_SECONDS))
    cap = max(base, float(config.AUTO_RECOVER_MAX_BACKOFF_SECONDS))
    return min(cap, base * (2 ** max(0, int(attempt) - 1)))


def _end_run_for_step(conn: sqlite3.Connection, wf: dict, step: dict, *,
                      now: str, failure_class: str | None = None,
                      failure_message: str | None = None, daemon=None) -> None:
    """步骤失败/重排时结束其关联 run，避免残留 running 占住角色、阻断 advance 重派。"""
    run_id = step.get("run_id")
    if not run_id:
        return
    row = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or row["status"] in ("completed", "failed", "abandoned"):
        return
    # 步骤结束/重排：清掉指向旧 run 的入站回切标记；lease 过期/失败时必须
    # 终止旧进程，避免 run 已判失败但旧 Attempt 继续写日志/占用角色。
    from . import dispatch as dispatch_service
    from . import runs as runs_service  # 惰性导入避免循环
    dispatch_service.clear_inbound_context_returns(conn, run_id)
    try:
        runs_service.terminate_run_process(conn, str(run_id), daemon=daemon)
    except Exception:  # noqa: BLE001 — fencing still isolates a late writer
        pass
    # CAS：只结束仍活跃的 run；终态（完成/放弃/已失败）不被覆盖。
    runs_service.set_status(
        conn, run_id, "failed", ended_at=now,
        failure_class=failure_class, failure_message=failure_message,
        from_statuses=run_status.ACTIVE_RUN_STATUSES, commit=False,
        # 旧语义：工作流步骤失败结束 run 时保留原 suspend_kind，且事件
        # 记为 system/workflow；活动归属仍指向步骤角色。
        actor_type="system", actor="workflow",
        activity_role=step["role_slug"], clear_suspend_kind=False)


def _run_row_for_step(conn: sqlite3.Connection, step: dict) -> dict | None:
    run_id = str(step.get("run_id") or "").strip()
    if not run_id:
        return None
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row is not None else None


def _last_run_action(conn: sqlite3.Connection, run_id: str | None) -> str:
    if not run_id:
        return ""
    row = conn.execute(
        "SELECT kind, payload_json FROM activities WHERE run_id=? "
        "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
    if row is None:
        return ""
    kind = str(row["kind"] or "").strip()
    payload = jloads(row["payload_json"], {}) or {}
    detail = ""
    if isinstance(payload, dict):
        detail = str(payload.get("body") or payload.get("summary")
                     or payload.get("status") or "").strip()
    return f"{kind}: {detail}" if detail else kind


def _technical_failure_note(conn: sqlite3.Connection, step: dict,
                            run_row: dict | None,
                            failure_class: str | None) -> str:
    """Build the bounded evidence note injected into the cold retry CIC (#368)."""
    from . import runs as runs_service
    from .failure_taxonomy import format_failure_note

    row = run_row or {}
    log_tail = ""
    try:
        log_tail = runs_service.read_log_tail_text(
            row.get("log_path"), limit=8000).strip()
    except Exception:  # noqa: BLE001 —— 证据缺失不阻断失败处理
        log_tail = ""
    message = str(row.get("failure_message") or "").strip()
    error_tail = "\n".join(part for part in (message, log_tail) if part)
    files = [str(path) for path in (step.get("scope_paths") or [])
             if str(path).strip()]
    artifact = step.get("artifact") or {}
    if isinstance(artifact, dict):
        for item in artifact.get("files") or []:
            if isinstance(item, dict) and item.get("path"):
                files.append(str(item["path"]))
    attempted = (
        f"自动恢复 {int(step.get('recovery_count') or 0)} 次；"
        f"返工 {int(step.get('rework_count') or 0)} 次")
    return format_failure_note(
        failure_class=failure_class or step.get("failure_reason"),
        last_action=_last_run_action(conn, row.get("id") or step.get("run_id")),
        error_tail=error_tail, files=files, attempted_fixes=attempted)


def _clear_technical_failure_session(conn: sqlite3.Connection, wf: dict,
                                     step: dict, note: str, *,
                                     daemon=None) -> None:
    """Drop the failed Slice Native Session before the retry Run (#368).

    Clears both the in-memory daemon slot (so a live process cannot ``--resume``)
    and the persisted ``role_task_sessions`` row (so the next spawn starts cold
    even after a backend restart). Only the failed ``(slice, stage)`` slot is
    touched; other stages/slices keep their own sessions.
    """
    from . import daemon as daemon_service
    from . import daemon_common

    role = step["role_slug"]
    task_id = wf["task_id"]
    slice_id = str(step.get("step_id") or "") or None
    stage = step.get("stage")
    mgr = daemon
    if mgr is None:
        try:
            mgr = daemon_service.get_manager()
        except Exception:  # noqa: BLE001 —— 无 manager 时仍清持久槽
            mgr = None
    if mgr is not None:
        try:
            mgr.mark_needs_fresh_context(
                role, note, task_id=task_id, slice_id=slice_id, stage=stage)
        except Exception:  # noqa: BLE001 —— 内存清理失败不阻断 DB 清理
            pass
    key = daemon_common.context_key(
        task_id, step.get("cycle_key"), stage=stage, slice_id=slice_id)
    daemon_common.clear_session(
        conn, role, note, task_key_value=key, task_id=task_id,
        slice_id=slice_id, stage=stage)


def _escalate_step_failure_card(conn: sqlite3.Connection, wf: dict,
                                step: dict, wid: str, step_id: str,
                                fc: str, reason: str, now: str) -> None:
    """One non-blocking inbox card for a stalled/provider-limited step."""
    if str(step.get("slice_kind") or "") in ("loop_body", "loop_slice"):
        # Loop Slices use the Cycle/Loop aggregate escalation below so a
        # multi-Slice failure never multiplies per-Slice cards.
        return
    try:
        from . import runtime_quota, step_failure
        step_failure.escalate(
            conn, workflow_id=wid, step_id=step_id,
            task_id=wf["task_id"], role_slug=step.get("role_slug"),
            reason=reason, failure_class=fc,
            runtime_id=runtime_quota.runtime_of_role(
                conn, step.get("role_slug")),
            now=now)
    except Exception:  # noqa: BLE001 —— escalation must not break failure path
        pass


def _emit_provider_paused_comment(conn: sqlite3.Connection, wf: dict,
                                  step: dict, wid: str, step_id: str,
                                  fc: str, now: str, *,
                                  auto_retry: bool) -> None:
    if auto_retry:
        failure_body = (
            f"工作流步骤「{step['title']}」（{step['role_slug']}）因配额/限流"
            f"（{fc}）暂停，已安排自动重试（冷却结束后检查运行时状态并派发）；"
            "也可在收件箱点击「恢复运行时并重试」或重试该步骤。")
        event = "step_retry_scheduled"
    else:
        failure_body = (
            f"工作流步骤「{step['title']}」（{step['role_slug']}）因配额/限流"
            f"（{fc}）暂停，未自动重试；配额恢复后请在收件箱点击"
            "「恢复运行时并重试」或重试该步骤。")
        event = "step_failed"
    ledger.emit_activity(
        conn, task_id=wf["task_id"],
        role_slug="workflow",
        kind="comment",
        payload=jdumps({"body": failure_body,
                 "event": event, "workflow_id": wid, "step_id": step_id,
                 "failure_class": fc, "auto_recovered": 0}),
        now=now)


def fail_step(conn: sqlite3.Connection, wid: str, step_id: str, reason: str,
              category: str = "agent_error",
              failure_class: str | None = None, *,
              daemon=None) -> None:
    """run 失败/失联：先指数退避自动重试，不 @human；预算耗尽才判失败并留非阻塞通知。

    业界实践（Kubernetes restart backoff / Temporal activity retry / GitHub Actions
    rerun）都是“有限次重试 + 指数退避 + 非阻塞告警”，而不是把恢复挂在人工在场。
    评审、gate、审批等 HITL 确认点不在此路径，仍必须自然人处理。

    #368：技术失败（超时/进程丢失/环境错误/崩溃/供应商错误）在重试前清空该
    Slice 的 Native Session，并把 ≤500 token 的结构化失败注记写入下一次冷 CIC。
    人工驳回/返工/澄清保留会话；``system_restart``（ADR-0007）不消耗失败预算、
    不清上下文；``token_budget_exceeded`` 不是技术失败。
    #370：自动恢复也消耗步骤级总唤醒预算；预算容不下这一次恢复时，步骤以
    非可重试的 ``step_wake_budget_exhausted`` 失败，并只升级一次人工。
    """
    wf = get_workflow(conn, wid)
    if wf is None:
        return
    step = next((s for s in wf["steps"] if s["step_id"] == step_id), None)
    if step is None or step["status"] != "running":
        return
    now = now_iso()
    run_row = _run_row_for_step(conn, step)
    fc = str(failure_class or category or "")
    if (run_row is not None
            and (fc in ("", "agent_error") or fc.startswith("agent_exit_"))):
        try:
            from . import runs as runs_service
            tail = runs_service.read_log_tail_text(
                run_row.get("log_path"), limit=32_000)
            evidence_text = "\n".join((
                str(reason or ""),
                str(run_row.get("failure_message") or ""), tail))
            outage = failure_taxonomy.network_outage_failure(evidence_text)
            if outage:
                fc = outage
        except Exception:  # noqa: BLE001 — evidence read must not block failure
            pass
    suspend_kind = (run_row or {}).get("suspend_kind")
    base_recovery = int(step.get("recovery_count") or 0)
    policy = durable_recovery.recovery_policy(
        fc, suspend_kind=suspend_kind, attempt=base_recovery + 1)
    # ADR-0007: restart is not agent failure; provider/context-fit cold retry
    # and terminal semantic/budget stops all come from the same policy table.
    restart = policy.category == durable_recovery.CATEGORY_RESTART
    provider_limit = policy.category == durable_recovery.CATEGORY_PROVIDER
    technical = bool(getattr(
        config, "TECHNICAL_FAILURE_FRESH_CONTEXT", True)) and policy.cold_session
    recovery = (base_recovery + 1 if policy.consume_budget
                else base_recovery)
    max_attempts = max(1, int(config.AUTO_RECOVER_MAX_ATTEMPTS))
    retryable = policy.retryable
    step_nudges = int(step.get("nudge_count") or 0)
    step_recoveries = int(step.get("recovery_count") or 0)
    # #370: an automatic recovery costs STEP_MAX_NUDGES wake units. If the
    # step's total wake budget cannot absorb it, stop retrying and fail with a
    # distinct non-retryable class; the one HumanTodo is raised below.
    if (bool(getattr(config, "STEP_WAKE_BUDGET_ENFORCE", True))
            and config.AUTO_RECOVER_ENABLED and retryable and not restart
            and not provider_limit and not policy.wake_budget_exempt
            and step_wake_budget.recovery_exhausted(
                step_nudges, step_recoveries)):
        fc = step_wake_budget.FAILURE_CLASS
        category = fc
        policy = durable_recovery.recovery_policy(fc, attempt=base_recovery + 1)
        technical = False
        retryable = False
        recovery = base_recovery + 1
    # 先结束旧 run 再清 run_id：否则旧 run 仍是活跃态，advance 会一直跳过该角色。
    _end_run_for_step(conn, wf, step, now=now,
                      failure_class=fc,
                      failure_message=reason, daemon=daemon)
    # #384: R0 shaping runs before the generic auto-recovery. It either resets
    # the step with a cold, shaped retry or stops the automatic path.
    try:
        from . import context_fit_remediation
        remediation = context_fit_remediation.try_remediation(
            conn, workflow_id=wid, wf=wf, step=step, run_row=run_row,
            failure_class=fc, reason=reason, category=category,
            now=now, daemon=daemon)
    except Exception:  # noqa: BLE001 — remediation must not break the failure path
        remediation = "noop"
    if remediation == "retried":
        conn.commit()
        return
    if remediation == "exhausted":
        retryable = False
    # #505: a remediation Attempt target failing must not fall through to a
    # terminal HumanTodo; record exhaustion state for automatic escalation.
    try:
        from . import evidence_remediation
        if evidence_remediation.is_attempt_target(conn, wid, step_id):
            outcome = evidence_remediation.handle_attempt_failure(
                conn, workflow_id=wid, wf=wf, step=step, reason=reason,
                failure_class=fc, now=now)
            if outcome.get("handled"):
                conn.commit()
                return
    except Exception:  # noqa: BLE001 — remediation must not break failure path
        pass
    # #505: deterministic missing-context failures with repairable evidence
    # gaps are taken over by automatic evidence remediation; never fall
    # through to a terminal HumanTodo for those cases.
    if fc == failure_taxonomy.FAILURE_CONTEXT_INPUT_MISSING:
        handled = False
        try:
            from . import evidence_remediation
            outcome = evidence_remediation.try_remediate_failure(
                conn, workflow_id=wid, wf=wf, step=step,
                failure_class=fc, reason=reason, now=now, daemon=daemon)
            handled = bool(outcome.get("handled"))
        except Exception:  # noqa: BLE001 — remediation must not break failure path
            handled = False
        if handled:
            conn.commit()
            return
    retry_allowed = (config.AUTO_RECOVER_ENABLED and retryable
                     and policy.retryable
                     and (not policy.consume_budget
                          or recovery <= max_attempts))
    if retry_allowed:
        delay = policy.delay_seconds
        next_at = (datetime.now(timezone.utc)
                   + timedelta(seconds=delay)).isoformat()
        failure_note = (
            _technical_failure_note(conn, step, run_row, fc)
            if technical else None)
        schedule = step_recovery.RetrySchedule(
            summary=reason, failure_reason=fc, recovery_count=recovery,
            next_retry_at=next_at, failure_note=failure_note)
        retried = step_recovery.requeue_step(
            conn, wid, step_id, cause=step_recovery.AUTO_RETRY,
            retry=schedule, now=now)
        if not retried:
            # 步骤已被提交/决策抢先推进：保留旧 run 收尾，但不再改写新状态。
            conn.commit()
            return
        if failure_note:
            _clear_technical_failure_session(
                conn, wf, step, failure_note, daemon=daemon)
        _step_activity(conn, wf["task_id"], step["role_slug"], step, "retrying", reason,
                       extra={"failure_reason": fc, "attempt": recovery,
                              "retry_at": next_at, "backoff_seconds": int(delay),
                              "category": policy.category,
                              "context_cleared": bool(failure_note)})
        if provider_limit:
            _escalate_step_failure_card(
                conn, wf, step, wid, step_id, fc, reason, now)
            _emit_provider_paused_comment(
                conn, wf, step, wid, step_id, fc, now, auto_retry=True)
        conn.commit()
        return
    failed = workflow_state.transition_step(
        conn, wid, step_id, "failed", from_statuses=("running",),
        fields={"summary": reason, "failure_reason": fc,
                "recovery_count": recovery, "next_retry_at": None,
                "lease_id": None, "fence_token": 0, "ended_at": now,
                "failure_note": None}, now=now)
    if not failed:
        conn.commit()
        return
    _step_activity(conn, wf["task_id"], step["role_slug"], step, "failed", reason,
                   extra={"failure_reason": fc, "attempt": recovery})
    try:
        from .. import slo_metrics
        slo_metrics.note_recovery_exhausted(
            kind="step", cause=fc or "failed",
            key=f"{wid}:{step_id}")
    except Exception:  # noqa: BLE001 —— telemetry must not break failure path
        pass
    # P3: a terminal ``step_stalled`` or provider-limit failure would otherwise
    # be invisible to the per-step inbox card (provider cards are runtime-wide
    # and may lack the workflow/step ids needed by "resume and retry"). One
    # non-blocking inbox card carries the workflow/step ids and failure class so
    # the human can resume the runtime and retry this exact step.
    if fc == "step_stalled" or fc in PROVIDER_LIMIT_FAILURE_CLASSES:
        _escalate_step_failure_card(
            conn, wf, step, wid, step_id, fc, reason, now)
    # #370: the step's total wake budget is exhausted — escalate exactly once
    # and never nudge or auto-recover this step again (it is terminal).
    if fc == step_wake_budget.FAILURE_CLASS and config.STEP_WAKE_BUDGET_ENFORCE:
        # Loop Slices use the Cycle/Loop aggregate escalation created by
        # durable_recovery below; flat steps keep the dedicated wake-budget card.
        if str(step.get("slice_kind") or "") not in ("loop_body", "loop_slice"):
            step_wake_budget.escalate(
                conn, workflow_id=wid, step_id=step_id,
                task_id=wf["task_id"], role_slug=step["role_slug"],
                nudge_count=step_nudges, recovery_count=step_recoveries,
                used=step_wake_budget.units(step_nudges, step_recoveries),
                budget=config.STEP_WAKE_BUDGET, now=now)
        try:
            from . import context_fit
            if run_row is not None:
                context_fit.observe_shadow(
                    conn, run_id=run_row["id"],
                    trigger=context_fit.TRIGGER_WAKE_BUDGET,
                    workflow_id=wid, step_id=step_id,
                    task_id=wf["task_id"], role_slug=step["role_slug"],
                    now=now)
        except Exception:  # noqa: BLE001 — shadow must not affect escalation
            pass
    # 非阻塞通知：写 comment 而不是 @human。human 回来后在任务时间线能看到；
    # 但系统不等待人工确认才能继续（依赖此步骤的其它步骤仍按依赖规则等待）。
    if fc in PROVIDER_LIMIT_FAILURE_CLASSES:
        _emit_provider_paused_comment(
            conn, wf, step, wid, step_id, fc, now, auto_retry=False)
    else:
        failure_body = (
            f"工作流步骤「{step['title']}」（{step['role_slug']}）"
            f"自动恢复 {recovery - 1} 次后仍失败：{reason}（{fc}）。"
            "已保留现场，可在任务详情重试该步骤。")
        ledger.emit_activity(
            conn, task_id=wf["task_id"],
            role_slug="workflow",
            kind="comment",
            payload=jdumps({"body": failure_body,
                     "event": "step_failed", "workflow_id": wid, "step_id": step_id,
                     "failure_class": fc,
                     "auto_recovered": recovery - 1}),
            now=now)
    # 最终失败：关闭该 step 的 open 委派，避免自动恢复/后续评审被永久阻塞。
    close_step_delegations(conn, wid, step_id, reason="step_failed")
    leases.release(
        conn, step.get("lease_id"), commit=False, ignore_inactive=True,
        owner=step.get("role_slug") or None,
        fence=step.get("fence_token"),
        run_id=step.get("run_id") or None)
    # #469: aggregate one actionable escalation per Cycle/Loop and clean the
    # unreachable pending failure closure (retry/skip reopens it later).
    try:
        durable_recovery.record_terminal_failure(
            conn, wf, step, reason=reason, failure_class=fc, now=now)
    except Exception:  # noqa: BLE001 — escalation must not lose the failure
        pass
    conn.commit()
    try:
        from . import experience_capture
        experience_capture.capture_failure(
            conn, wf["task_id"], run_id=step.get("run_id"), step_id=step_id,
            failure_class=category, actor=step.get("role_slug"))
    except Exception:  # noqa: BLE001 —— 捕获失败不影响失败处理
        pass
    try:
        from . import rsi as rsi_service
        rsi_service.observe_failure(
            conn, wf["task_id"], role=step.get("role_slug"), step_id=step_id,
            run_id=step.get("run_id"), failure_class=category)
    except Exception:  # noqa: BLE001 —— RSI 观测失败不影响失败处理
        pass
