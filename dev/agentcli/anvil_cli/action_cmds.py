"""Anvil CLI: Action Cards (prepare/list)."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    DEFAULT_TASK,
    HELP_CTX,
)

action_app = typer.Typer(help="Action Cards（危险操作先申请，人类批准后执行）",
                         context_settings=HELP_CTX)
app.add_typer(action_app, name="action")


@action_app.command("prepare")
def action_prepare(
    kind: str = typer.Option(..., "--kind", help="task.cancel | task.reopen"),
    task: str = typer.Option(DEFAULT_TASK, "--task", help="任务 id"),
    reason: str = typer.Option("", "--reason", help="申请原因"),
    json_out: bool = typer.Option(False, "--json"),
):
    """准备一张操作卡片，等待人类批准（不会直接执行）。"""
    out = _call("POST", "/api/v1/action-cards", {
        "kind": kind, "task_id": task, "reason": reason,
    })
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"操作卡片已创建：{out['id']}（pending，等待人类批准）")


@action_app.command("list")
def action_list(
    status: str = typer.Option("", "--status", help="pending|rejected|executed|failed"),
    json_out: bool = typer.Option(False, "--json"),
):
    """列出操作卡片。"""
    params = {"status": status} if status else None
    cards = _call("GET", "/api/v1/action-cards", params=params)
    if json_out:
        _emit(cards, True)
        return
    for c in cards:
        typer.echo(f"{c['id'][:8]}  {c['status']:9s}  {c['kind']:12s}  {c.get('reason') or ''}")
