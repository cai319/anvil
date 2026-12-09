"""Anvil CLI: first-run and self-maintenance commands."""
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
)
from .epilogs import (
    SELF_EPILOG,
)

@app.command("init")
def init_cmd(
    json_out: bool = typer.Option(False, "--json"),
):
    """首启引导：只发现运行时。Cindy 由后端启动时默认创建；不创建频道/角色模板。"""
    try:
        runtimes = _call("POST", "/api/v1/runtimes/discover") or []
    except typer.Exit:
        typer.echo("后端未启动：请先双击 anvil-server 再运行 anvil init。", err=True)
        raise
    ready = [r for r in runtimes if r.get("status") == "ready"]
    typer.echo(f"发现 {len(runtimes)} 个运行时，其中 {len(ready)} 个 ready：")
    for rt in runtimes:
        typer.echo(f"  - {rt.get('display_name')} ({rt.get('id')}) → {rt.get('status')}")
    if not ready:
        typer.echo("提示：没有 ready 的运行时，可用 `anvil` 手工注册或安装后重试。", err=True)

    # 即使没有 ready 运行时也确保内置助理存在；画像由后端定义，CLI 只触发幂等初始化。
    try:
        cindy = _call("POST", "/api/v1/roles/onboarding/ensure") or {}
        typer.echo(f"Cindy 任务助理已就绪：{cindy.get('display_name') or 'Cindy · 规划助理'}")
    except typer.Exit:
        typer.echo("提示：当前后端未提供 Cindy 自动初始化；重启后端后会自动创建。", err=True)

    if not ready:
        return
    typer.echo("下一步：打开界面创建频道和角色；Cindy 已由后端默认启用。")

@app.command("self", help="当前身份、会话与自我维护。", epilog=SELF_EPILOG,
              short_help="身份/会话：show/edit-instruction/propose/reset-context")
def self_cmd(
    action: str = typer.Argument("show"),
    file: str = typer.Option(None, "--file", help="instruction / proposal 内容文件"),
    field: str = typer.Option(None, "--field", help="propose 的字段（tools/responsibilities/...）"),
    rationale: str = typer.Option(None, "--rationale", help="提案依据"),
    risk: str = typer.Option(None, "--risk", help="提案风险"),
    task: str = typer.Option(None, "--task", help="reset-context 的任务 id（默认 $ANVIL_TASK_ID）"),
    reason: str = typer.Option(None, "--reason", help="reset-context 原因"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    """anvil self <show|edit-instruction|propose|reset-context>"""
    if action == "show":
        _emit(_call("GET", "/api/v1/me"), json_out)
    elif action == "edit-instruction":
        if not file:
            _usage_error(
                "self edit-instruction 需要 --file",
                "传入本地文件路径；例如 `anvil self edit-instruction --file instruction.md`。")
        try:
            content = _read_text_file(file)
        except OSError as exc:
            _usage_error(f"无法读取 --file: {exc}", "检查文件路径与读权限。")
        _emit(_call("POST", "/api/v1/me/instruction", {"content": content}), json_out)
    elif action == "propose":
        if not field or not file:
            _usage_error(
                "self propose 需要 --field 与 --file",
                "例如 `anvil self propose --field responsibilities --file proposal.json`；"
                "文件内容必须是 JSON。")
        try:
            proposed = json.loads(_read_text_file(file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取提案 JSON: {exc}", "检查 --file 路径与 JSON 语法。")
        _emit(_call("POST", "/api/v1/proposals", {
            "field": field, "proposed": proposed,
            "rationale": rationale, "risk": risk,
        }), json_out)
    elif action == "reset-context":
        tid = task or DEFAULT_TASK
        if not tid:
            _usage_error(
                "self reset-context 需要任务 id",
                "传 --task <id>，或设置 ANVIL_TASK_ID。")
        _emit(_call("POST", "/api/v1/me/session/reset", {
            "task_id": tid, "reason": reason or "",
        }), json_out)
    else:
        _usage_error(
            f"unknown self action: {action}",
            "可用动作: show/edit-instruction/propose/reset-context。运行 `anvil self -h`。")
