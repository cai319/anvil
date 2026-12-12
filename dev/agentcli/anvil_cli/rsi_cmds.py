"""Anvil CLI: role RSI observation/retro/eval commands."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    _usage_error,
    AGENT_SLUG,
    DEFAULT_TASK,
)

@app.command("rsi", help="角色 RSI：状态、观测、触发、复盘、回放评估与回填。",
             short_help="RSI：show/trigger/retro/eval/backfill")
def rsi_cmd(
    action: str = typer.Argument("show"),
    role: str = typer.Option(None, "--role", help="角色 slug（默认 ANVIL_AGENT_SLUG）"),
    task: str = typer.Option(None, "--task", help="retro 的任务 id（默认 ANVIL_TASK_ID）"),
    file: str = typer.Option(None, "--file", help="retro 内容文件"),
    suite: str = typer.Option(None, "--suite", help="eval/冻结 的隐藏回放 suite id"),
    freeze: bool = typer.Option(False, "--freeze",
                                help="冻结 suite（与 API 同一端点）"),
    candidate: str = typer.Option(None, "--candidate", help="eval 的候选 id"),
    version: int = typer.Option(None, "--version", help="eval 的候选版本号"),
    baseline: int = typer.Option(None, "--baseline", help="eval 的基线版本号"),
    limit: int = typer.Option(50, "--limit", help="观测条数上限"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    """anvil rsi <show|observations|trigger|retro|candidates|eval|backfill|suite>"""
    if action == "suite":
        # Suite operations are role-independent. Freeze uses the same endpoint
        # as the API, so both surfaces produce the same frozen digest.
        if freeze:
            if not suite:
                _usage_error("rsi suite --freeze 需要 --suite",
                             "例如 `anvil rsi suite --suite default --freeze`。")
            _emit(_call("POST", "/api/v1/rsi/suite/freeze",
                        params={"suite_id": suite}), json_out)
        else:
            _emit(_call("GET", "/api/v1/rsi/suite/status"), json_out)
        return
    slug = (role or AGENT_SLUG or "").strip()
    if not slug:
        _usage_error("rsi 需要角色 slug", "传 --role，或由运行时注入 ANVIL_AGENT_SLUG。")
    if action == "show":
        _emit(_call("GET", f"/api/v1/rsi/roles/{slug}/status"), json_out)
    elif action == "observations":
        _emit(_call("GET", f"/api/v1/rsi/roles/{slug}/observations",
                    params={"limit": limit}), json_out)
    elif action == "trigger":
        _emit(_call("GET", f"/api/v1/rsi/roles/{slug}/trigger"), json_out)
    elif action == "retro":
        tid = task or DEFAULT_TASK
        if not tid or not file:
            _usage_error("rsi retro 需要 --task 与 --file",
                         "例如 `anvil rsi retro --task T-1 --file retro.md`。")
        try:
            content = _read_text_file(file)
        except OSError as exc:
            _usage_error(f"无法读取 --file: {exc}", "检查文件路径与读权限。")
        _emit(_call("POST", f"/api/v1/rsi/roles/{slug}/retro",
                    {"task_id": tid, "content": content}), json_out)
    elif action == "backfill":
        _emit(_call("POST", f"/api/v1/rsi/roles/{slug}/backfill",
                    params={"limit": limit}), json_out)
    elif action == "candidates":
        _emit(_call("GET", "/api/v1/rsi/candidates",
                    params={"role": slug}), json_out)
    elif action == "eval":
        if not suite or (not candidate and not version):
            _usage_error(
                "rsi eval 需要 --suite 与 --candidate 或 --version",
                "例如 `anvil rsi eval --suite default --candidate P-...`。")
        payload = {"suite_id": suite, "candidate_id": candidate,
                   "candidate_version": version, "baseline_version": baseline}
        _emit(_call("POST", f"/api/v1/rsi/roles/{slug}/evaluations",
                    {k: v for k, v in payload.items() if v is not None}),
              json_out)
    else:
        _usage_error(f"unknown rsi action: {action}",
                     "可用动作: show/observations/trigger/retro/candidates/eval/backfill。")
