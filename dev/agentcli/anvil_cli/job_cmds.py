"""Anvil CLI: background job list/status/wait/retry (#453)."""
from __future__ import annotations

import time

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _usage_error,
    HELP_CTX,
)
from .generated_status_vocab import TERMINAL_BACKGROUND_JOB_STATUSES

job_app = typer.Typer(
    help="后台作业：查看进行中/完成/失败状态，等待或重试失败作业。",
    context_settings=HELP_CTX)
app.add_typer(job_app, name="job")


@job_app.command("list")
def job_list_cmd(
    kind: str = typer.Option(None, "--kind", help="按类型过滤，如 role.generate"),
    status: str = typer.Option(None, "--status", help="按状态过滤"),
    task: str = typer.Option(None, "--task", help="按任务 id 过滤"),
    limit: int = typer.Option(50, "--limit", help="最多返回条数"),
    json_out: bool = typer.Option(False, "--json"),
):
    """列出当前身份可见的后台作业。"""
    params: dict = {"limit": str(limit)}
    if kind:
        params["kind"] = kind
    if status:
        params["status"] = status
    if task:
        params["task_id"] = task
    _emit(_call("GET", "/api/v1/jobs", None, params), json_out)


@job_app.command("status")
def job_status_cmd(
    job_id: str = typer.Argument(..., help="后台作业 id"),
    json_out: bool = typer.Option(False, "--json"),
):
    """查询单个后台作业的状态与结果/错误。"""
    _emit(_call("GET", f"/api/v1/jobs/{job_id}"), json_out)


@job_app.command("wait")
def job_wait_cmd(
    job_id: str = typer.Argument(..., help="后台作业 id"),
    interval: float = typer.Option(0.5, "--interval", help="轮询间隔秒数"),
    timeout: float = typer.Option(300.0, "--timeout", help="最长等待秒数"),
    json_out: bool = typer.Option(False, "--json"),
):
    """轮询直到后台作业结束；失败/超时退出码 1。"""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        job = _call("GET", f"/api/v1/jobs/{job_id}") or {}
        status = str(job.get("status") or "")
        if status in TERMINAL_BACKGROUND_JOB_STATUSES:
            _emit(job, json_out)
            if status != "succeeded":
                raise typer.Exit(1)
            return
        if time.monotonic() >= deadline:
            _emit(job, json_out)
            typer.echo(
                f"error: 后台作业 {job_id} 在 {timeout:g}s 内未完成（{status}）",
                err=True)
            raise typer.Exit(1)
        time.sleep(max(0.05, interval))


@job_app.command("retry")
def job_retry_cmd(
    job_id: str = typer.Argument(..., help="后台作业 id"),
    json_out: bool = typer.Option(False, "--json"),
):
    """重试失败/超时的后台作业（仅 owner 或 human）。"""
    _emit(_call("POST", f"/api/v1/jobs/{job_id}/retry", {}), json_out)
