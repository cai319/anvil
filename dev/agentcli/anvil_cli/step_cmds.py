"""Anvil CLI: workflow step commands (submit/plan/decide/escalate/...)."""
from __future__ import annotations

import json

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    _usage_error,
    HELP_CTX,
)
from .epilogs import (
    STEP_EPILOG,
)

step_app = typer.Typer(help="工作流步骤（show/plan/submit/decide/escalate/replan）",
                       context_settings=HELP_CTX, epilog=STEP_EPILOG)
app.add_typer(step_app, name="step")

slice_app = typer.Typer(
    help="只读查看 canonical Slice 生命周期与阻塞原因",
    context_settings=HELP_CTX)
app.add_typer(slice_app, name="slice")


def _render_slices(out: dict) -> None:
    slices = out.get("slices") or []
    typer.echo(f"workflow {out.get('workflow_id') or '-'}: {len(slices)} slice(s)")
    for sl in slices:
        sid = sl.get("slice_id") or sl.get("step_id") or "?"
        status = sl.get("status") or "pending"
        ready = sl.get("ready")
        blocked = sl.get("blocked_reason")
        extra = ""
        if ready is True:
            extra = " ready=true"
        elif blocked:
            extra = f" ready=false blocked_reason={blocked}"
            obj = (sl.get("blocked") or {}).get("object_id")
            if obj:
                extra += f" blocked_object={obj}"
        kind = sl.get("slice_kind") or ""
        role = sl.get("role_slug") or "-"
        typer.echo(f"{sid:4s} {status:10s} role={role} kind={kind or '-'}{extra}")
        details = []
        if sl.get("cycle_id"):
            details.append(f"cycle_id={sl.get('cycle_id')}")
        if sl.get("logical_step_id"):
            details.append(f"logical_step_id={sl.get('logical_step_id')}")
        if sl.get("run_id"):
            details.append(f"run_id={sl.get('run_id')}")
        if details:
            typer.echo("     " + " ".join(details))


def _slice_query(*, cycle_id: str | None = None, slice_id: str | None = None,
                 status: str | None = None, limit: int | None = None,
                 offset: int | None = None) -> dict:
    params: dict = {}
    if cycle_id:
        params["cycle_id"] = cycle_id
    if slice_id:
        params["slice_id"] = slice_id
    if status:
        params["status"] = status
    if limit is not None:
        params["limit"] = limit
    if offset is not None:
        params["offset"] = offset
    return params


@slice_app.command("list", epilog="""\b
示例:
  anvil slice list WF-1
  anvil slice list WF-1 --cycle-id C1 --status pending --json
""")
def slice_list(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    cycle_id: str = typer.Option(None, "--cycle-id", help="按 canonical Cycle 过滤"),
    status: str = typer.Option(None, "--status", help="按 Slice 生命周期状态过滤"),
    limit: int = typer.Option(None, "--limit", help="分页大小"),
    offset: int = typer.Option(None, "--offset", help="分页偏移"),
    json_out: bool = typer.Option(False, "--json"),
):
    """列出 canonical Slice 的生命周期与派生 readiness/阻塞原因。"""
    out = _call(
        "GET", f"/api/v1/workflows/{workflow_id}/execution-slices",
        params=_slice_query(cycle_id=cycle_id, status=status,
                            limit=limit, offset=offset))
    if json_out:
        _emit(out, True)
        return
    _render_slices(out or {})


@slice_app.command("show", epilog="""\b
示例:
  anvil slice show WF-1 S1
  anvil slice show WF-1 --slice-id S1 --json
""")
def slice_show(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    slice_id_arg: str = typer.Argument(None, help="Slice ID（也可用 --slice-id）"),
    slice_id: str = typer.Option(None, "--slice-id", help="canonical Slice ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """查看单个 Slice 的生命周期与阻塞原因。"""
    target = slice_id or slice_id_arg
    if not target:
        _usage_error("缺少 Slice ID", "传位置参数或 --slice-id。")
    out = _call(
        "GET", f"/api/v1/workflows/{workflow_id}/execution-slices",
        params=_slice_query(slice_id=target))
    if json_out:
        _emit(out, True)
        return
    _render_slices(out or {})


@step_app.command("submit", epilog="""\b
示例:
  anvil step submit WF-1 S2 --summary "接口完成" --evidence-file evidence.json
  anvil step submit WF-1 S2 --summary "修复完成" --changed-paths src/auth.ts,src/api.ts
  anvil step submit WF-1 S1.auth.scope --summary "切片 spec" --slice-spec-file spec.json

规则: 只对 running 步骤提交；不要用 task submit。409 时先 `anvil step show WF-1`。
slice scope 步骤用 --slice-spec-file 提交结构化切片的执行契约；test 类验收项由引擎在
base 上跑红校验。
摘要要让非技术读者看懂：先写结论与需要人类做什么，给选项/推荐/下一步。
涉及具体交付件时，--summary 必须逐项列出性质、内容简介与绝对路径；无交付件时写「本次提交无具体交付件」。
""")
def step_submit(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    step_id: str = typer.Argument(..., help="步骤 ID（如 S1）"),
    summary: str = typer.Option(
        "", "--summary",
        help="完成摘要；让非技术读者看懂；涉及交付件时逐项写性质、内容简介与绝对路径"),
    evidence_file: str = typer.Option(
        "", "--evidence-file", help="证据 JSON 文件（数组）"),
    changed_paths: str = typer.Option(
        "", "--changed-paths", help="本步骤改动的路径，逗号分隔"),
    slice_spec_file: str = typer.Option(
        "", "--slice-spec-file",
        help="切片 spec JSON 文件（仅 slice scope 步骤；提交后引擎在 base 上跑红校验）"),
    candidate_version_ref: str = typer.Option(
        "", "--candidate-version-ref",
        help="不可变候选引用：git:<sha> / artifact:<digest> / manifest:<sha256>；"
             "可变路径或分支会被拒绝"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交当前工作流步骤（完成后必须调用；不要用 task submit）。"""
    body: dict = {"summary": summary, "changed_paths": _csv(changed_paths)}
    if evidence_file:
        try:
            body["evidence"] = json.loads(_read_text_file(evidence_file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取 --evidence-file: {exc}",
                         "传 JSON 数组文件；例如 "
                         "[{\"kind\":\"test\",\"ref\":\"pytest tests/ -q\",\"label\":\"全绿\"}]。")
        if not isinstance(body["evidence"], list):
            _usage_error("--evidence-file 顶层必须是 JSON 数组",
                         "例如 [{\"kind\":\"file\",\"ref\":\"src/auth.ts\"}]。")
    if slice_spec_file:
        try:
            body["slice_spec"] = json.loads(_read_text_file(slice_spec_file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取 --slice-spec-file: {exc}",
                         "传 JSON 对象文件；字段见 `anvil step submit -h`。")
        if not isinstance(body["slice_spec"], dict):
            _usage_error("--slice-spec-file 顶层必须是 JSON 对象",
                         "字段：acceptance/seam/out_of_scope/contract/deliverables/stubs。")
    if candidate_version_ref:
        body["candidate_version_ref"] = candidate_version_ref
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/steps/{step_id}/submit", body)
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"步骤 {step_id} 已提交（{'等待人工审核' if any(s['step_id'] == step_id and s['status'] == 'submitted' and s['gate'] for s in out.get('steps', [])) else '已通过，工作流继续推进'}）")


def _csv(value: str) -> list[str]:
    return [x.strip() for x in value.split(",") if x.strip()]


@step_app.command("replan", epilog="""\b
示例:
  anvil step replan WF-1 S1.auth.scope --reason "验收口径需要调整" \\
      --slice-spec-file spec-v2.json
  anvil step replan WF-1 S1.auth.scope --reason "需要人工批准弱化" --approve

规则: 只能对已锁定 spec 的切片触发；复用驳回重开 scope 与下游。
删除检查、降为 manual、改断言但无新红证据 → 必须由 human 批准（--approve 或人物身份）。
每片最多 1 次，第二次需要人工批准；重开后必须重新提交 spec 以重跑红校验。
""")
def step_replan(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    step_id: str = typer.Argument(..., help="切片步骤 ID（任一切片步骤或 scope）"),
    reason: str = typer.Option(..., "--reason", help="replan 原因（必填）"),
    slice_spec_file: str = typer.Option(
        "", "--slice-spec-file", help="新的切片 spec JSON 文件（可选）"),
    red_evidence: str = typer.Option(
        "", "--red-evidence", help="新的引擎红跑作业 id，逗号分隔"),
    approve: bool = typer.Option(
        False, "--approve", help="人工批准弱化/第二次 replan（需 human 身份）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """显式 replan：重开切片 scope，记录原因与新旧 spec 哈希。"""
    body: dict = {"reason": reason, "red_evidence": _csv(red_evidence)}
    if slice_spec_file:
        try:
            body["slice_spec"] = json.loads(_read_text_file(slice_spec_file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取 --slice-spec-file: {exc}",
                         "传 JSON 对象文件；字段见 `anvil step submit -h`。")
        if not isinstance(body["slice_spec"], dict):
            _usage_error("--slice-spec-file 顶层必须是 JSON 对象",
                         "字段：acceptance/seam/out_of_scope/contract/deliverables/stubs。")
    if approve:
        body["approve"] = True
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/steps/{step_id}/replan", body)
    if json_out:
        _emit(out, True)
    else:
        scope = next((s for s in out.get("steps", [])
                      if s.get("step_id") == step_id), {})
        count = (scope.get("slice_replan") or {}).get("count")
        typer.echo(f"步骤 {step_id} 已 replan（第 {count or 1} 次）；"
                   "scope 与下游已回到 pending，需重新提交 spec 以重跑红校验。")


@step_app.command("decide", epilog="""\b
示例:
  anvil step decide WF-1 S6 --approve --feedback "证据充分，通过"
  anvil step decide WF-1 S6 --reject --feedback "缺少回归证据" --rework-targets S3,S4

规则: 必须且只能给 --approve 或 --reject；reject 未指定范围时只重做当前步骤。
""")
def step_decide(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    step_id: str = typer.Argument(..., help="decision 步骤 ID"),
    approve: bool = typer.Option(False, "--approve", help="通过"),
    reject: bool = typer.Option(False, "--reject", help="打回重做"),
    feedback: str = typer.Option("", "--feedback", help="决策结论 / 打回原因"),
    rework_targets: str = typer.Option(
        "", "--rework-targets", help="打回范围，逗号分隔的步骤 ID"),
    reasons: str = typer.Option("", "--reason", help="结构化原因，逗号分隔"),
    override_reason: str = typer.Option(
        "", "--override-reason", help="人工覆盖 AI/联合决策时的理由"),
    packet_id: str = typer.Option("", "--packet", help="决策针对的 packet ID"),
    acknowledge_stale: bool = typer.Option(
        False, "--acknowledge-stale", help="确认接受过期证据"),
    verdicts_file: str = typer.Option(
        "", "--verdicts-file",
        help="逐项验收判定 JSON 文件（manual 项必需；引擎 verdict 不可覆盖）"),
    evidence_file: str = typer.Option(
        "", "--evidence-file",
        help="证据 JSON 文件（数组：{kind: file|artifact|job|url, ref, sha256?}）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """决策角色通过或打回 decision 步骤（只能二选一）。"""
    if approve == reject:
        _usage_error(
            "必须且只能给 --approve 或 --reject",
            "例如 `anvil step decide WF-1 S6 --approve --feedback \"通过\"`。")
    body = {
        "approve": approve,
        "feedback": feedback,
        "rework_targets": _csv(rework_targets),
        "reasons": _csv(reasons),
        "override_reason": override_reason or None,
        "packet_id": packet_id or None,
        "acknowledge_stale": acknowledge_stale,
    }
    if verdicts_file:
        try:
            verdicts = json.loads(_read_text_file(verdicts_file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取 --verdicts-file: {exc}",
                         "传 JSON 数组："
                         "[{\"id\":\"m1\",\"status\":\"met|unmet|n.a.\","
                         "\"evidence_refs\":[\"...\"]}]。")
        if not isinstance(verdicts, list):
            _usage_error("--verdicts-file 顶层必须是 JSON 数组",
                         "每项 {id, status, evidence_refs}。")
        body["verdicts"] = verdicts
    if evidence_file:
        try:
            body["evidence"] = json.loads(_read_text_file(evidence_file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取 --evidence-file: {exc}",
                         "证据 JSON 顶层必须是数组。")
        if not isinstance(body["evidence"], list):
            _usage_error("--evidence-file 顶层必须是 JSON 数组",
                         "每项 {kind: file|artifact|job|url, ref, sha256?}。")
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/steps/{step_id}/decide", body)
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"决策步骤 {step_id} 已{'提交' if approve else '打回重做'}")


@step_app.command("escalate", epilog="""\b
示例:
  anvil step escalate WF-1 S6 --reason "高风险发布，证据不足" --proposed-decision reject
  anvil step escalate WF-1 S6 --reason "需要人工确认" --triggers risk,compliance
  anvil step escalate WF-1 S6 --reason "附本步骤新鲜证据后升级" --evidence-file evidence.json

规则: 只用于 decision 步骤；升级后 packet 留给自然人最终决定。
""")
def step_escalate(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    step_id: str = typer.Argument(..., help="decision 步骤 ID"),
    reason: str = typer.Option(..., "--reason", help="升级原因"),
    triggers: str = typer.Option("", "--triggers", help="触发原因，逗号分隔"),
    proposed_decision: str = typer.Option(
        "", "--proposed-decision", help="建议结论 approve|reject"),
    proposed_feedback: str = typer.Option("", "--proposed-feedback"),
    evidence_file: str = typer.Option(
        "", "--evidence-file",
        help="本步骤新鲜证据 JSON 文件（数组：{kind: file|artifact|job|url, ref, sha256?}）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """证据不足/风险超限时把决策升级给自然人（可附带新鲜证据）。"""
    body: dict = {
        "reason": reason,
        "triggers": _csv(triggers),
        "proposed_decision": proposed_decision or None,
        "proposed_feedback": proposed_feedback or None,
    }
    if evidence_file:
        try:
            body["evidence"] = json.loads(_read_text_file(evidence_file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取 --evidence-file: {exc}",
                         "证据 JSON 顶层必须是数组。")
        if not isinstance(body["evidence"], list):
            _usage_error("--evidence-file 顶层必须是 JSON 数组",
                         "每项 {kind: file|artifact|job|url, ref, sha256?}。")
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/steps/{step_id}/escalate", body)
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"决策步骤 {step_id} 已升级人工")


@step_app.command("packet", epilog="""\b
示例:
  anvil step packet WF-1 S6
  anvil step packet WF-1 S6 --json

用于查看 gate/decision 的 review packet、证据与历史决策。
""")
def step_packet(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    step_id: str = typer.Argument(..., help="步骤 ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """查看 gate/decision 的 review packet 与历史决策。"""
    out = _call("GET", f"/api/v1/workflows/{workflow_id}/steps/{step_id}/packet")
    if json_out:
        _emit(out, True)
        return
    packet = out.get("packet")
    if not packet:
        typer.echo("该步骤尚未生成 packet（可能还未提交或不在审核中）")
        return
    typer.echo(f"问题：{packet.get('question')}")
    typer.echo(f"权限：{packet.get('authority')} · 状态：{packet.get('status')}")
    for e in packet.get("evidence") or []:
        mark = "新鲜" if e.get("fresh", True) else "过期"
        typer.echo(f"- [{e.get('kind')}] {e.get('ref')} {e.get('label') or ''} ({mark})")
    for a in packet.get("acceptance") or []:
        refs = a.get("evidence_refs") or []
        suffix = f" 证据 {', '.join(refs)}" if refs else ""
        typer.echo(f"- [{a.get('status', 'unknown')}] {a.get('criterion')}{suffix}")
    for d in out.get("decisions") or []:
        typer.echo(f"决策：{d.get('decider')} {d.get('decision')} {d.get('feedback') or ''}")
        for v in d.get("verdicts") or []:
            typer.echo(f"  · {v.get('id')} {v.get('status')}")


@step_app.command("plan", epilog="""\b
plan.json 最小结构（legacy：plan_slices + 顶层 loop）:
  {"rationale":"按模块切片",
   "slices":[{"id":"auth","title":"认证模块",
              "scope_paths":["src/auth/**"],"objective":"...",
              "instructions":"...","acceptance":["..."],
              "execute_steps":[{"id":"static","title":"静态审计",
                                "instructions":"..."}]}]}

新模型（无顶层 loop）：盘点步骤产出运行时 cycles:
  {"rationale":"按模块盘点",
   "cycles":[{"key":"auth","title":"认证模块",
              "delivers":["用户可完成登录"],
              "acceptance":["认证用例通过"],
              "entry":["依赖已就绪"],"blocked_by":[]}]}

示例:
  anvil step plan WF-1 S1 --file plan.json

规则: 切片/cycles 只描述范围/粒度/轮次，不得指定角色或 loop 阶段；角色由 Cindy 的 loop 模板定义。
""")
def step_plan(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    step_id: str = typer.Argument(..., help="plan_slices 步骤 ID"),
    file: str = typer.Option(..., "--file", help="切片/cycles 计划 JSON 文件"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交切片计划或盘点 cycles（plan_slices 步骤）。

    legacy workflow 按顶层 loop 模板生成每片小闭环；新模型只保存运行时 cycles，
    供后续 step-level loop 通过 `cycles.from_step` 消费。
    """
    try:
        plan = json.loads(_read_text_file(file))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取切片计划: {exc}",
                     "检查 --file 路径与 JSON 语法；最小结构见 `anvil step plan -h`。")
    if not isinstance(plan, dict) or not (
            isinstance(plan.get("slices"), list)
            or isinstance(plan.get("cycles"), list)):
        _usage_error("切片计划必须是包含 slices 或 cycles 数组的 JSON 对象",
                     "最小结构见 `anvil step plan -h`；空项目可用 \"slices\": []。")
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/steps/{step_id}/plan", plan)
    if json_out:
        _emit(out, True)
        return
    if isinstance(plan.get("cycles"), list):
        typer.echo(f"盘点 cycles 已提交：{len(plan['cycles'])} 个")
        return
    generated = [s for s in out.get("steps", []) if s.get("source_step_id") == step_id]
    typer.echo(f"切片计划已提交：生成 {len(generated)} 个切片步骤")


@step_app.command("show", epilog="""\b
示例:
  anvil step show WF-1
  anvil step show WF-1 --json

输出每个步骤的状态、角色、依赖与 summary；pending 步骤下方会给出未被激活的原因
（依赖未完成、退避、角色忙、活跃 run、lease 未释放、治理闸门等）。
""")
def step_show(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """查看工作流各步骤状态。"""
    out = _call("GET", f"/api/v1/workflows/{workflow_id}")
    if json_out:
        _emit(out, True)
        return
    dispatch = out.get("dispatch") or {}
    typer.echo(f"工作流 {workflow_id}  状态 {out.get('status')}  "
               f"更新 {out.get('updated_at') or '-'}")
    if dispatch.get("note"):
        typer.echo(f"注意：{dispatch['note']}")
    revision = out.get("pending_revision")
    if revision:
        impact = revision.get("impact") or {}
        typer.echo(f"待审批修订：{revision.get('draft_id')} · "
                   f"{impact.get('classification')} · {impact.get('summary')}")
    reasons_by_step = {
        item["step_id"]: item.get("reasons") or []
        for item in dispatch.get("pending") or []
    }
    blocked_by_step = {
        item["step_id"]: item.get("blocked_reason")
        for item in dispatch.get("pending") or []
        if item.get("blocked_reason")
    }
    for st in out.get("steps", []):
        gate = " [gate]" if st.get("gate") else ""
        kind = ""
        if st.get("kind") == "decision":
            kind = " [decision]"
        elif st.get("kind") == "plan_slices":
            kind = " [plan_slices]"
        st_cycle = st.get("cycle_key")
        slice_info = f" cycle={st_cycle}" if st_cycle else ""
        rework = ""
        if st.get("kind") == "decision":
            rework = f" rework={st.get('rework_count', 0)}/{st.get('max_rework', 0)}"
        on_reject = ""
        if st.get("on_reject"):
            on_reject = " on_reject=" + ",".join(st["on_reject"])
        typer.echo(
            f"{st['step_id']:4s} {st['status']:10s} {st['role_slug']:12s} "
            f"{st['title']}{gate}{kind}{slice_info}{rework}{on_reject}")
        if st.get("status") == "pending":
            reasons = reasons_by_step.get(st["step_id"]) or []
            blocked = (blocked_by_step.get(st["step_id"])
                       or st.get("blocked_reason"))
            if reasons:
                suffix = f"  blocked_reason={blocked}" if blocked else ""
                typer.echo(f"     ↳ {'; '.join(reasons)}{suffix}")
            elif blocked:
                typer.echo(f"     ↳ blocked_reason={blocked}")
