"""Anvil CLI: sandbox status/self-check/provision."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _usage_error,
    AGENT_SLUG,
    HELP_CTX,
)

sandbox_app = typer.Typer(
    help="执行沙箱：查看底座/自检；Windows 上一次性准备 WSL2 严格档。",
    context_settings=HELP_CTX)
app.add_typer(sandbox_app, name="sandbox")


def _human_only(action: str) -> None:
    if AGENT_SLUG:
        typer.echo(
            f"error: sandbox {action} 仅限 human；角色/Agent 执行会 403。"
            "请 @human 在宿主终端执行。", err=True)
        raise typer.Exit(4)


@sandbox_app.command("status")
def sandbox_status_cmd(json_out: bool = typer.Option(False, "--json")):
    """查看标准档/严格档后端、能力与警告。"""
    _human_only("status")
    _emit(_call("GET", "/api/v1/sandbox/status"), json_out)


@sandbox_app.command("self-check")
def sandbox_self_check_cmd(
    force: bool = typer.Option(
        False, "--force", help="忽略金丝雀缓存重跑（修复环境后使用）"),
    runtime_id: str = typer.Option(
        None, "--runtime", help="只检查指定运行时（默认 DEFAULT_RUNTIME）"),
    async_mode: bool = typer.Option(
        False, "--async", help="立即返回 job handle（随后用 anvil job wait/status 查询）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """运行沙箱自检：profile 预检 + 目标运行时的真实 Bash 金丝雀。"""
    _human_only("self-check")
    body = {"force": bool(force), "runtime_id": runtime_id}
    params = {"async": "true"} if async_mode else None
    _emit(_call("POST", "/api/v1/sandbox/self-check", body, params), json_out)


@sandbox_app.command("provision")
def sandbox_provision_cmd(
    consent: bool = typer.Option(
        False, "--consent",
        help="确认执行兼容入口（wsl_direct 无需 root 准备）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """Windows：WSL2 兼容入口；wsl_direct 不需要 provisioning。"""
    _human_only("provision")
    if not consent:
        _usage_error(
            "缺少 --consent",
            "该命令仅为兼容旧脚本；wsl_direct 不需要 root 安装或专用用户。")
    _emit(_call("POST", "/api/v1/sandbox/provision", {"consent": True}), json_out)
