"""Anvil CLI: read-only runtime subagent observations."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _usage_error,
    HELP_CTX,
)

subagent_app = typer.Typer(
    help="运行时子代理（只读观测；由父运行时管理，Anvil 不调度/不唤醒）",
    context_settings=HELP_CTX)
app.add_typer(subagent_app, name="subagent")


@subagent_app.command("list")
def subagent_list(
    run: str = typer.Option(None, "--run", help="按 run id 查询"),
    role: str = typer.Option(None, "--role", help="按角色查询历史"),
    task: str = typer.Option(None, "--task", help="按任务查询"),
    status: str = typer.Option(
        None, "--status", help="running|completed|interrupted"),
    limit: int = typer.Option(50, "--limit"),
    json_out: bool = typer.Option(False, "--json"),
):
    """列出运行时 subagent 观测记录（只读，不创建/终止/唤醒）。"""
    if run:
        path = f"/api/v1/runs/{run}/subagents"
    elif task:
        path = f"/api/v1/tasks/{task}/subagents"
    elif role:
        path = f"/api/v1/roles/{role}/subagents"
    else:
        _usage_error(
            "subagent list 需要 --run / --task / --role 之一",
            "例如 `anvil subagent list --run <run-id>` 或 "
            "`anvil subagent list --role auditor --status interrupted`。")
    params: dict = {"limit": limit}
    if status:
        params["status"] = status
    out = _call("GET", path, params=params)
    if json_out:
        _emit(out, True)
        return
    if not out:
        typer.echo("（无记录）")
        return
    for it in out:
        result = str(it.get("result_summary") or "").replace("\n", " ")[:120]
        typer.echo(
            f"[{it.get('status')}] {it.get('subagent_type') or it.get('tool_name') or 'subagent'}"
            f" · {it.get('description') or ''}"
            f" · run={it.get('run_id')} step={it.get('step_id') or '-'}"
            + (f" · {result}" if result else "")
            + (f" · {it.get('interrupt_reason')}"
               if it.get("interrupt_reason") else ""))
