"""Anvil CLI: in-flight workflow revision/ledger commands."""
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
    REVISE_EPILOG,
)

workflow_app = typer.Typer(
    help="运行中 workflow 的增量修订（不重启执行）",
    context_settings=HELP_CTX,
    epilog=REVISE_EPILOG)
app.add_typer(workflow_app, name="workflow")


@workflow_app.command("revise", epilog=REVISE_EPILOG)
def workflow_revise(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    file: str = typer.Option(..., "--file", help="修订 intent JSON 文件"),
    preview: bool = typer.Option(False, "--preview", help="只分析影响，不创建草案"),
    rationale: str = typer.Option(None, "--rationale", help="修订原因/目标"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交或预览运行中 workflow 的增量修订。"""
    try:
        payload = json.loads(_read_text_file(file))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取修订文件: {exc}",
                     "检查 --file 路径与 JSON 语法；示例见 `anvil workflow revise -h`。")
    if not isinstance(payload, dict):
        _usage_error("修订文件必须是 JSON 对象",
                     "顶层包含 intent；示例见 `anvil workflow revise -h`。")
    intent = payload.get("intent") if isinstance(payload.get("intent"), dict) else payload
    reason = rationale or payload.get("rationale") or payload.get("goal")
    if preview:
        out = _call("POST", f"/api/v1/workflows/{workflow_id}/revisions/preview",
                    {"intent": intent})
        if json_out:
            _emit(out, True)
            return
        typer.echo(f"classification: {out.get('classification')}  "
                   f"safe: {out.get('safe')}")
        typer.echo(out.get("summary") or "")
        for item in out.get("blocked_by") or []:
            typer.echo(f"  blocked {item.get('step_id')}: "
                       f"{item.get('status')} · {item.get('reason')}")
        return
    draft = _call("POST", f"/api/v1/workflows/{workflow_id}/revisions",
                  {"intent": intent, "rationale": reason}) or {}
    impact = (draft.get("tree") or {}).get("impact") or {}
    if json_out:
        _emit(draft, True)
    else:
        typer.echo(f"修订草案已提交：{draft.get('id')}（等待 human 批准）")
        typer.echo(impact.get("summary") or "")
        typer.echo("批准后原地应用，不重启当前执行。")


@workflow_app.command("ledger", epilog="""\b
示例:
  anvil workflow ledger WF-1
  anvil workflow ledger WF-1 --json

输出检查台账与指标报告：N_total / N_qualified / 有效红占比 / harness 错误红占比 /
可机械化占比（按 test、command、file_assert 分列）/ 假通过输入 / 人工返工 /
human authority 片占比 / replan 与弱化计数。
""")
def workflow_ledger(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """查看引擎检查台账与指标报告。"""
    out = _call("GET", f"/api/v1/workflows/{workflow_id}/check-ledger")
    if json_out:
        _emit(out, True)
        return
    typer.echo(f"workflow {workflow_id}")
    typer.echo(f"N_total={out.get('n_total')}  N_qualified={out.get('n_qualified')}")
    valid = out.get("valid_red") or {}
    typer.echo(f"有效红: {valid.get('count')}/{valid.get('qualified')} "
               f"({valid.get('ratio')})")
    harness = out.get("harness_error_red") or {}
    typer.echo(f"harness 错误红: {harness.get('count')}/{harness.get('total')} "
               f"({harness.get('ratio')})")
    mech = out.get("mechanizable") or {}
    parts = [f"{kind}={mech.get(kind, {}).get('count')}"
             for kind in ("test", "command", "file_assert", "manual")]
    typer.echo(f"可机械化: {mech.get('count')}/{out.get('n_total')} "
               f"({mech.get('ratio')})  " + " ".join(parts))
    false_pass = out.get("false_pass") or {}
    typer.echo(f"假通过输入: decide 放行 {false_pass.get('decide_passed_slices')} 片, "
               f"审计缺陷 {false_pass.get('audited_defect_slices')} 片, "
               f"rate={false_pass.get('rate')}")
    rework = out.get("human_rework") or {}
    typer.echo(f"人工返工: {rework.get('count')} "
               f"(reject {rework.get('human_rejects')} / retry {rework.get('retries')} "
               f"/ reopen {rework.get('reopens')})")
    authority = out.get("human_authority_slices") or {}
    typer.echo(f"human authority 片: {authority.get('human')}/{authority.get('total')} "
               f"({authority.get('ratio')})")
    replan = out.get("replan") or {}
    typer.echo(f"replan: {replan.get('count')}  弱化: {replan.get('weakening')}")


@workflow_app.command("slices")
def workflow_slices(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    cycle_id: str = typer.Option(None, "--cycle-id", help="按 canonical Cycle 过滤"),
    status: str = typer.Option(None, "--status", help="按 Slice 状态过滤"),
    json_out: bool = typer.Option(False, "--json"),
):
    """只读列出 canonical Slice 生命周期与阻塞原因。"""
    from .step_cmds import _render_slices, _slice_query
    out = _call(
        "GET", f"/api/v1/workflows/{workflow_id}/execution-slices",
        params=_slice_query(cycle_id=cycle_id, status=status))
    if json_out:
        _emit(out, True)
        return
    _render_slices(out or {})


@workflow_app.command("explain")
@workflow_app.command("dispatch-plan")
def workflow_explain(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """解释每个 pending Slice 的 dispatch/Blocked(reason) 与资源分配（只读）。"""
    out = _call("GET", f"/api/v1/workflows/{workflow_id}/dispatch-plan") or {}
    if json_out:
        _emit(out, True)
        return
    summary = out.get("summary") or {}
    typer.echo(
        f"workflow {workflow_id} status={out.get('workflow_status') or '-'} "
        f"mode={out.get('mode') or '-'}")
    typer.echo(
        f"pending={summary.get('pending_count', 0)} "
        f"dispatch={summary.get('dispatch_count', 0)} "
        f"blocked={summary.get('blocked_count', 0)} "
        f"blocked_by_reason={summary.get('blocked_by_reason') or {}}")
    for item in out.get("dispatches") or []:
        res = item.get("resource") or {}
        typer.echo(
            f"  DISPATCH {item.get('slice_id') or item.get('step_id')} "
            f"role={item.get('role_slug') or '-'} "
            f"slot={res.get('capacity_slot', '-')}/{res.get('role_limit', '-')} "
            f"runtime={res.get('runtime_id') or '-'}")
    for item in out.get("pending") or []:
        if item.get("action") == "dispatch":
            continue
        reason = item.get("blocked_reason") or item.get("action") or "blocked"
        obj = (item.get("blocked") or {}).get("object_id")
        suffix = f" object={obj}" if obj else ""
        typer.echo(
            f"  {str(item.get('action') or 'defer').upper()} "
            f"{item.get('slice_id') or item.get('step_id')} "
            f"reason={reason}{suffix}")


@workflow_app.command("bind-roles")
def workflow_bind_roles(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    file: str = typer.Option(..., "--file", help="Meeple->Role JSON 文件"),
    json_out: bool = typer.Option(False, "--json"),
):
    """写入 workflow 的唯一 Meeple->Role 绑定（human 评审）。"""
    try:
        payload = json.loads(_read_text_file(file))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取绑定文件: {exc}", "检查 --file 路径与 JSON 语法。")
    mapping = payload.get("meeple_role_binding") if isinstance(payload, dict) else None
    mapping = mapping or payload
    if not isinstance(mapping, dict):
        _usage_error("绑定文件必须是 Meeple->Role JSON 对象")
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/bind-roles",
                {"meeple_role_binding": mapping})
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"绑定已写入：{workflow_id}")
        for key in sorted(mapping):
            typer.echo(f"  {key} → {mapping[key]}")


@workflow_app.command("contract")
def workflow_contract(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """显示 workflow 契约层：Meeple→Role 绑定与 Logical Step 角色投影。"""
    out = _call("GET", f"/api/v1/workflows/{workflow_id}/contract")
    if json_out:
        _emit(out, True)
        return
    typer.echo(
        f"workflow {workflow_id}  revision={out.get('revision_no')}  "
        f"status={out.get('revision_status')}")
    mapping = out.get("meeple_role_binding") or {}
    typer.echo("Meeple→Role 绑定：")
    if mapping:
        for key in sorted(mapping):
            typer.echo(f"  {key} → {mapping[key]}")
    else:
        typer.echo("  （无）")
    for step in out.get("steps") or []:
        sid = step.get("step_id") or "?"
        slot = step.get("meeple_slot")
        role = step.get("role_slug") or "-"
        suffix = f" · Meeple {slot}" if slot else ""
        typer.echo(f"- {sid} {step.get('title') or ''} → {role}{suffix}")
        for logical in step.get("logical_steps") or []:
            lid = logical.get("logical_step_id") or "?"
            lslot = logical.get("meeple_slot")
            lrole = logical.get("role_slug") or "-"
            lsuffix = f" · Meeple {lslot}" if lslot else ""
            typer.echo(f"    · {lid} {logical.get('title') or ''} → {lrole}{lsuffix}")


@workflow_app.command("split-plan")
def workflow_split_plan(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    file: str = typer.Option(..., "--file", help="Split Plan JSON 文件"),
    loop_item_id: str = typer.Option(
        None, "--loop-item-id",
        help="Loop Step id / loop_key / canonical loop_item_id（可省略自动解析）"),
    producer_slice_id: str = typer.Option(
        None, "--producer-slice-id",
        help="Split Planner 生产步骤 id（可省略自动解析）"),
    publish: bool = typer.Option(False, "--publish", help="提交后立即发布"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交 Cycle Split Plan；可选立即发布。

    计划必须精确覆盖获批 Loop Body 的全部 Logical Step，声明每个 Cycle 的
    物料、依赖顺序与首片；role_overrides 只允许授权角色。提交/发布幂等。
    """
    try:
        payload = json.loads(_read_text_file(file))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取计划文件: {exc}", "检查 --file 路径与 JSON 语法。")
    if not isinstance(payload, dict):
        _usage_error("计划文件必须是 JSON 对象")
    if loop_item_id:
        payload = {**payload, "loop_item_id": loop_item_id}
    if producer_slice_id:
        payload = {**payload, "producer_slice_id": producer_slice_id}
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/cycle-split-plans", payload)
    if publish:
        out = _call("POST", f"/api/v1/cycle-split-plans/{out.get('plan_id')}/publish", {})
    if json_out:
        _emit(out, True)
    else:
        typer.echo(
            f"plan {out.get('plan_id')} state={out.get('state')} "
            f"loop={out.get('loop_item_id') or '-'} "
            f"cycles={len(out.get('cycles') or [])}")
        if out.get("state") == "published":
            for cycle in out.get("cycles") or []:
                typer.echo(
                    f"  - {cycle.get('cycle_key')} entry="
                    f"{cycle.get('entry_logical_step_id') or '-'}")


@workflow_app.command("split-context")
def workflow_split_context(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """只读查看 Split Planner 契约：获批 Loop Body Logical Steps 与生产步骤。"""
    out = _call("GET", f"/api/v1/workflows/{workflow_id}/split-plan-context")
    if json_out:
        _emit(out, True)
        return
    limits = out.get("limits") or {}
    typer.echo(
        f"workflow {workflow_id}  "
        f"limits cycles={limits.get('max_cycles')} slices={limits.get('max_slices')}")
    for loop in out.get("loops") or []:
        source = loop.get("cycles_source") or {}
        typer.echo(
            f"- loop {loop.get('step_id')} (key={loop.get('loop_key') or '-'}) "
            f"source={source.get('kind')} producer="
            f"{loop.get('split_plan_producer_step_id') or '-'}")
        if loop.get("legacy_cycle_source"):
            typer.echo("  legacy Cycle source is read-only; new plans require Split Plan")
        for step in loop.get("logical_steps") or []:
            deps = ",".join(step.get("depends_on") or [])
            typer.echo(
                f"  · {step.get('logical_step_id')} {step.get('title') or ''} "
                f"role={step.get('role_slug') or '-'}"
                + (f" depends_on={deps}" if deps else ""))


@workflow_app.command("split-plans")
def workflow_split_plans(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    loop_item_id: str = typer.Option(None, "--loop-item-id"),
    json_out: bool = typer.Option(False, "--json"),
):
    """只读列出 workflow 的 Cycle Split Plan。"""
    params = f"?loop_item_id={loop_item_id}" if loop_item_id else ""
    out = _call("GET", f"/api/v1/workflows/{workflow_id}/cycle-split-plans{params}")
    if json_out:
        _emit(out, True)
        return
    plans = out.get("plans") or []
    typer.echo(f"workflow {workflow_id}: {len(plans)} plan(s)")
    for plan in plans:
        typer.echo(
            f"- {plan.get('plan_id')} state={plan.get('state')} "
            f"loop={plan.get('loop_item_id') or '-'} "
            f"cycles={len(plan.get('cycles') or [])}")


@workflow_app.command("approve")
def workflow_approve(
    workflow_id: str = typer.Argument(..., help="工作流 ID"),
    json_out: bool = typer.Option(False, "--json"),
):
    """human 批准最新 workflow revision。"""
    out = _call("POST", f"/api/v1/workflows/{workflow_id}/approve", {})
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"revision 已批准：{out.get('approved_revision_id')}")
