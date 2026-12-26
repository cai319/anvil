"""Anvil CLI: issue-board finding commands."""
from __future__ import annotations

import json

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    _usage_error,
    DEFAULT_TASK,
    HELP_CTX,
)
from .epilogs import (
    FINDING_EPILOG,
)

finding_app = typer.Typer(
    help="问题板 finding：reviewer 填写结构化安全 finding，human 在页面确认。",
    context_settings=HELP_CTX,
    epilog=FINDING_EPILOG,
)
app.add_typer(finding_app, name="finding")

FINDING_TEMPLATE = {
    "title": "一句话问题标题",
    "risk_type": "injection",
    "severity": "high",
    "module": "模块/目录",
    "function_name": "问题函数",
    "file_path": "relative/path/to/file.c",
    "line_numbers": "123-145",
    "preconditions": "触发前置条件",
    "reasoning_chain": "从输入到风险的完整推理链",
    "risk_description": "问题风险描述",
    "attack_path": "入口 -> source -> 传播 -> sink；说明数据流",
    "trigger_point": "具体触发点",
    "poc_status": "not_verified",
    "poc": "PoC 复现步骤；未验证时写清原因",
    "fix_priority": "P1",
    "fix_suggestion": "修复建议",
    "confidence": 80,
    # Optional H2 evidence refs, validated through the evidence seam.
    # "evidence": [{"kind": "file", "ref": "reports/proof.txt"}],
    # "evidence_autofill": False,
}


@finding_app.command("template")
def finding_template(json_out: bool = typer.Option(False, "--json")):
    """输出 finding JSON 模板（含枚举与字段说明）。"""
    body = {
        "template": FINDING_TEMPLATE,
        "enums": {
            "risk_type": ["injection", "authn_authz", "info_disclosure", "ssrf",
                          "path_traversal", "deserialization", "race_condition",
                          "memory_safety", "logic_flaw", "crypto", "supply_chain",
                          "dos", "config", "other"],
            "severity": ["critical", "high", "medium", "low", "info"],
            "fix_priority": ["P0", "P1", "P2", "P3"],
            "poc_status": ["provided", "not_verified", "not_applicable"],
            "confidence": "0-100 整数",
        },
    }
    _emit(body, True)


def _finding_task(task: str | None) -> str:
    tid = task or DEFAULT_TASK
    if not tid:
        _usage_error("finding 命令需要任务 id",
                     "传 --task <id> 或设置 ANVIL_TASK_ID。")
    return tid


def _read_json_file(path: str) -> dict:
    try:
        payload = json.loads(_read_text_file(path))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取 finding JSON: {exc}",
                     "检查 --file 路径与 JSON 语法；模板见 `anvil finding template`。")
    if not isinstance(payload, dict):
        _usage_error("finding JSON 必须是对象", "见 `anvil finding template`。")
    return payload


@finding_app.command("add")
def finding_add(
    file: str = typer.Option(..., "--file", help="finding JSON 文件"),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    submit: bool = typer.Option(False, "--submit", help="创建后立即提交"),
    json_out: bool = typer.Option(False, "--json"),
):
    """创建一条 finding 草稿；--submit 同时提交给 human 确认。"""
    tid = _finding_task(task)
    out = _call("POST", f"/api/v1/tasks/{tid}/findings", _read_json_file(file))
    if submit:
        out = _call("POST", f"/api/v1/tasks/{tid}/findings/{out['id']}/submit")
    _emit(out, json_out)
    if not json_out:
        typer.echo(f"finding 已{'提交' if submit else '保存为草稿'}：{out.get('id')}")


@finding_app.command("update")
def finding_update(
    finding_id: str = typer.Argument(...),
    file: str = typer.Option(..., "--file", help="finding JSON 文件"),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """更新 finding：draft/changes_requested，或作者在 human 处置前修正 submitted。"""
    tid = _finding_task(task)
    _emit(_call("PATCH", f"/api/v1/tasks/{tid}/findings/{finding_id}",
                _read_json_file(file)), json_out)


@finding_app.command("withdraw")
def finding_withdraw(
    finding_id: str = typer.Argument(...),
    note: str = typer.Option(None, "--note", help="撤回说明"),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """作者撤回自己 submitted 且未被人处置的 finding（终态 withdrawn）。"""
    tid = _finding_task(task)
    _emit(_call("POST", f"/api/v1/tasks/{tid}/findings/{finding_id}/withdraw",
                {"note": note}), json_out)


@finding_app.command("contest")
def finding_contest(
    finding_id: str = typer.Argument(...),
    note: str = typer.Option(..., "--note", help="异议说明（必填）"),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """reviewer 对他人的 submitted finding 提出异议并唤醒作者。"""
    tid = _finding_task(task)
    _emit(_call("POST", f"/api/v1/tasks/{tid}/findings/{finding_id}/contest",
                {"note": note}), json_out)


@finding_app.command("resubmit")
def finding_resubmit(
    finding_id: str = typer.Argument(...),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """作者在 changes_requested 后重新提交 finding。"""
    tid = _finding_task(task)
    _emit(_call("POST", f"/api/v1/tasks/{tid}/findings/{finding_id}/resubmit"),
          json_out)


@finding_app.command("submit")
def finding_submit(
    finding_id: str = typer.Argument(...),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交 finding 给 human 确认；所有必填字段必须完整。"""
    tid = _finding_task(task)
    _emit(_call("POST", f"/api/v1/tasks/{tid}/findings/{finding_id}/submit"), json_out)


@finding_app.command("list")
def finding_list(
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    status: str = typer.Option(None, "--status"),
    severity: str = typer.Option(None, "--severity"),
    json_out: bool = typer.Option(False, "--json"),
):
    """列出当前任务的 findings。"""
    tid = _finding_task(task)
    params = {k: v for k, v in (("status", status), ("severity", severity)) if v}
    _emit(_call("GET", f"/api/v1/tasks/{tid}/findings", params=params), json_out)


@finding_app.command("show")
def finding_show(
    finding_id: str = typer.Argument(...),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """查看 finding 详情。"""
    tid = _finding_task(task)
    _emit(_call("GET", f"/api/v1/tasks/{tid}/findings/{finding_id}"), json_out)


@finding_app.command("complete")
def finding_complete(
    summary: str = typer.Option(..., "--summary", help="完成说明；无问题也必须写明范围/依据"),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """标记问题板完成，任务随后进入 human 最终评审。"""
    tid = _finding_task(task)
    _emit(_call("POST", f"/api/v1/tasks/{tid}/findings/complete",
                {"summary": summary}), json_out)


@finding_app.command("delete")
def finding_delete(
    finding_id: str = typer.Argument(...),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
):
    """删除 draft/changes_requested finding。"""
    tid = _finding_task(task)
    _call("DELETE", f"/api/v1/tasks/{tid}/findings/{finding_id}")
    typer.echo(f"finding 已删除：{finding_id}")


quality_app = typer.Typer(help="任务决策、专业核实与独立复核。", context_settings=HELP_CTX)
app.add_typer(quality_app, name="quality")


@quality_app.command("list")
def quality_list(task: str = typer.Option(None, "--task"),
                 json_out: bool = typer.Option(False, "--json")):
    """查看当前处理人、允许的动作、版本及决定记录。"""
    _emit(_call("GET", f"/api/v1/tasks/{_finding_task(task)}/quality-reviews"), json_out)


@quality_app.command("create")
def quality_create(file: str = typer.Option(..., "--file", help="含 title、scope、mode、owner_role 的 JSON"),
                   task: str = typer.Option(None, "--task"),
                   json_out: bool = typer.Option(False, "--json")):
    """创建事项。角色只能提议，人工确认授权后生效。"""
    _emit(_call("POST", f"/api/v1/tasks/{_finding_task(task)}/quality-reviews",
                _read_json_file(file)), json_out)


@quality_app.command("act")
def quality_act(review_id: str = typer.Argument(...),
                action: str = typer.Argument(..., help="使用 list 返回的本人 actions"),
                version: int = typer.Option(..., "--version", min=1),
                note: str = typer.Option(..., "--note", help="判断、依据或退回理由"),
                role: str = typer.Option(None, "--role", help="改派时指定的任务角色"),
                task: str = typer.Option(None, "--task"),
                json_out: bool = typer.Option(False, "--json")):
    """提交自己的意见，过期版本不能覆盖新决定。"""
    _emit(_call("POST", f"/api/v1/tasks/{_finding_task(task)}/quality-reviews/{review_id}/actions",
                {"action": action, "version": version, "note": note, "role": role}), json_out)
