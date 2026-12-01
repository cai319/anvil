"""Anvil CLI: step/path leases and reservations."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    DEFAULT_TASK,
    HELP_CTX,
)

lease_app = typer.Typer(help="执行租约与路径预留", context_settings=HELP_CTX)
app.add_typer(lease_app, name="lease")


@lease_app.command("list")
def lease_list(
    task: str = typer.Option(DEFAULT_TASK, "--task", help="任务 id"),
    json_out: bool = typer.Option(False, "--json"),
):
    """查看任务当前的执行租约与路径预留。"""
    out = _call("GET", f"/api/v1/tasks/{task}/leases")
    if json_out:
        _emit(out, True)
        return
    active_steps = [s for s in out.get("steps") or [] if s.get("lease_status") == "active"]
    for s in active_steps:
        typer.echo(f"step {s['step_id']}: {s.get('holder')} fence={s.get('fence_token')} "
                   f"until {s.get('expires_at')}")
    for p in out.get("paths") or []:
        if p.get("status") == "active":
            path = str(p.get("resource_key", "")).split(":", 1)[-1]
            typer.echo(f"path {path}: {p.get('holder')} until {p.get('expires_at')}")
    if not active_steps and not any(p.get("status") == "active" for p in out.get("paths") or []):
        typer.echo("没有活跃租约")


@lease_app.command("reserve")
def lease_reserve(
    paths: list[str] = typer.Argument(..., help="要预留的相对路径，可多个"),
    task: str = typer.Option(DEFAULT_TASK, "--task", help="任务 id"),
    ttl: float = typer.Option(0, "--ttl", help="租约秒数（0=默认）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """预留路径，避免多个角色同时写同一文件。"""
    body = {"paths": paths, "ttl_seconds": ttl or None}
    out = _call("POST", f"/api/v1/tasks/{task}/reservations", body)
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"已预留 {len(paths)} 个路径")


@lease_app.command("release")
def lease_release(
    paths: list[str] = typer.Argument(..., help="要释放的相对路径"),
    task: str = typer.Option(DEFAULT_TASK, "--task", help="任务 id"),
    json_out: bool = typer.Option(False, "--json"),
):
    """释放当前角色持有的路径预留。"""
    out = _call("DELETE", f"/api/v1/tasks/{task}/reservations", {"paths": paths})
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"已释放 {out.get('released', 0)} 个路径")
