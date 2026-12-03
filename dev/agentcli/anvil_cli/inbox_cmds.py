"""Anvil CLI: pull-mode agent inbox."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _reject_cycle_alias,
    _reject_slice_alias,
    DEFAULT_TASK,
    HELP_CTX,
)
from .epilogs import (
    INBOX_EPILOG,
)

inbox_app = typer.Typer(help="Agent 收件箱（拉模式）", context_settings=HELP_CTX,
                        epilog=INBOX_EPILOG)
app.add_typer(inbox_app, name="inbox")


@inbox_app.command("check")
def inbox_check(
    task: str = typer.Option(DEFAULT_TASK, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    cycle_id: str = typer.Option(
        None, "--cycle-id",
        help="只看该迭代（cycle）canonical id（默认取当前 run 的迭代）"),
    slice_id: str = typer.Option(
        None, "--slice-id", help="只看该 slice 的未读消息"),
    slice_alias: str = typer.Option(
        None, "--slice", hidden=True, callback=_reject_slice_alias,
        help="已移除；请使用 --slice-id / --cycle-id"),
    cycle_alias: str = typer.Option(
        None, "--cycle", hidden=True, callback=_reject_cycle_alias,
        help="已移除；请使用 --cycle-id"),
    task_wide: bool = typer.Option(False, "--task-wide", help="显式拉取整个任务的消息"),
    limit: int = typer.Option(30, "--limit"),
    json_out: bool = typer.Option(False, "--json"),
):
    """拉取 cursor 之后的未读消息（不推进 cursor）。"""
    params: dict = {"task_id": task, "limit": limit}
    if cycle_id:
        params["cycle_id"] = cycle_id
    if slice_id:
        params["slice_id"] = slice_id
    if task_wide:
        params["task_wide"] = "true"
    out = _call("GET", "/api/v1/me/inbox", params=params)
    if json_out:
        _emit(out, True)
        return
    out_cycle = out.get("cycle_key")
    scope = f" · 迭代 {out_cycle}" if out_cycle else " · task-wide"
    typer.echo(f"未读 {out['unread']} 条（cursor={out['cursor']}{scope}）")
    for it in out["items"]:
        typer.echo(f"[{it['id']}] {it['role']} · {it['kind']}: {it['text'][:200]}")
    if not out["items"]:
        typer.echo("（无未读消息）")
    else:
        commit_extra = ""
        if out_cycle:
            commit_extra += f" --cycle-id {out_cycle}"
        elif task_wide:
            commit_extra += " --task-wide"
        typer.echo(f"处理完后：anvil inbox commit --task {task}{commit_extra} "
                   f"--up-to {out['items'][-1]['id']}")


@inbox_app.command("commit")
def inbox_commit(
    up_to: int = typer.Option(..., "--up-to", help="已处理到的最大消息 id"),
    task: str = typer.Option(DEFAULT_TASK, "--task", help="任务 id（默认 $ANVIL_TASK_ID）"),
    cycle_id: str = typer.Option(
        None, "--cycle-id",
        help="提交该迭代（cycle）的 cursor（canonical id）"),
    slice_id: str = typer.Option(
        None, "--slice-id", help="提交该 slice 的 cursor"),
    slice_alias: str = typer.Option(
        None, "--slice", hidden=True, callback=_reject_slice_alias,
        help="已移除；请使用 --slice-id / --cycle-id"),
    cycle_alias: str = typer.Option(
        None, "--cycle", hidden=True, callback=_reject_cycle_alias,
        help="已移除；请使用 --cycle-id"),
    task_wide: bool = typer.Option(False, "--task-wide", help="提交整个任务的 cursor"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交 cursor（只前进；崩溃未提交会重复投递，at-least-once）。"""
    payload: dict = {"task_id": task, "up_to": up_to}
    if cycle_id:
        payload["cycle_id"] = cycle_id
    if slice_id:
        payload["slice_id"] = slice_id
    if task_wide:
        payload["task_wide"] = True
    out = _call("POST", "/api/v1/me/inbox/commit", payload)
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"cursor 已提交：{out['cursor']}")
