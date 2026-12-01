"""Anvil CLI: scheduled reminders."""
from __future__ import annotations

from typing import Any

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _usage_error,
    AGENT_SLUG,
)
from .epilogs import (
    REMINDER_EPILOG,
)

@app.command("reminder", help="定时提醒（cron / 延时 / 条件）。", epilog=REMINDER_EPILOG,
              short_help="定时提醒：add/list/remove/fire-now")
def reminder_cmd(
    action: str = typer.Argument("list"),
    target: str = typer.Argument(None, help="remove 时的 reminder id"),
    cron: str = typer.Option(None, "--cron"),
    in_: str = typer.Option(None, "--in", help="延时，如 2h / 30m"),
    when: str = typer.Option(None, "--when", help="条件：任务 id（done 时触发）"),
    prompt: str = typer.Option(None, "--prompt", help="到期时注入给角色的提示"),
    role: str = typer.Option(None, "--role", help="角色 slug（默认取 ANVIL_AGENT_SLUG）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """anvil reminder <add|list|remove|fire-now>"""
    role_slug = role or AGENT_SLUG or None
    if action == "add":
        if sum(bool(x) for x in (in_, when, cron)) != 1:
            _usage_error(
                "reminder add 需要且只能指定 --in / --when / --cron 之一",
                "示例: --in 30m、--when <task-id>、--cron \"0 9 * * *\"。")
        payload: dict[str, Any] = {"role_slug": role_slug, "prompt": prompt}
        if in_:
            seconds = _parse_duration(in_)
            from datetime import datetime, timedelta
            payload.update({"kind": "at", "fire_at": (datetime.now().astimezone() + timedelta(seconds=seconds)).isoformat()})
        elif when:
            payload.update({"kind": "when", "when_condition": when})
        else:
            payload.update({"kind": "cron", "cron_expr": cron})
        _emit(_call("POST", "/api/v1/reminders", payload), json_out)
    elif action == "list":
        _emit(_call("GET", "/api/v1/reminders", params={"role_slug": role_slug} if role_slug else None), json_out)
    elif action == "remove":
        if not target:
            _usage_error("reminder remove 需要 id",
                         "先 `anvil reminder list` 查看 id，再 `anvil reminder remove <id>`。")
        _emit(_call("DELETE", f"/api/v1/reminders/{target}"), json_out)
    elif action == "fire-now":
        if not target:
            _usage_error("reminder fire-now 需要 id",
                         "先 `anvil reminder list` 查看 id，再 `anvil reminder fire-now <id>`。")
        _emit(_call("POST", f"/api/v1/reminders/{target}/fire-now", {}), json_out)
    else:
        _usage_error(
            f"unknown reminder action: {action}",
            "可用动作: add/list/remove/fire-now。运行 `anvil reminder -h` 查看示例。")

def _parse_duration(text: str) -> int:
    """解析 30m / 2h / 1d。"""
    units = {"m": 60, "h": 3600, "d": 86400, "s": 1}
    try:
        unit = text[-1].lower()
        return int(float(text[:-1]) * units[unit])
    except (KeyError, ValueError, IndexError):
        _usage_error(f"无法解析时长: {text}",
                     "使用 <数字><单位>，单位支持 s/m/h/d；例如 30m、2h、1d。")
