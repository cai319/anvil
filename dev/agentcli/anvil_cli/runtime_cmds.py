"""Anvil CLI: runtime proposals/matrix and whoami."""
from __future__ import annotations

import json

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    _usage_error,
)

@app.command("runtime", help="运行时提案与兼容性矩阵。",
             short_help="运行时：matrix/propose/evidence/list/show/export")
def runtime_cmd(
    action: str = typer.Argument("proposals"),
    proposal_id: str = typer.Argument(None),
    component_type: str = typer.Option(None, "--type", help="skill/mcp_server/..."),
    component_key: str = typer.Option(None, "--component", help="组件 key"),
    title: str = typer.Option(None, "--title", help="提案标题"),
    summary_file: str = typer.Option(None, "--summary-file", help="现象/影响摘要文件"),
    proposed_file: str = typer.Option(None, "--proposed-file", help="建议修改文件"),
    evidence_file: str = typer.Option(None, "--evidence-file", help="证据 JSON 文件"),
    severity: str = typer.Option("major", "--severity"),
    status: str = typer.Option(None, "--status"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    """anvil runtime <matrix|propose|evidence|proposals|show|export>"""
    if action == "matrix":
        _emit(_call("GET", "/api/v1/runtimes/compatibility"), json_out)
    elif action == "proposals":
        _emit(_call("GET", "/api/v1/runtime-proposals",
                    params={"status": status} if status else None), json_out)
    elif action == "show":
        if not proposal_id:
            _usage_error("runtime show 需要提案 id", "例如 `anvil runtime show RTP-...`。")
        _emit(_call("GET", f"/api/v1/runtime-proposals/{proposal_id}"), json_out)
    elif action == "propose":
        if not component_type or not component_key or not title:
            _usage_error("runtime propose 需要 --type/--component/--title",
                         "用 `anvil runtime propose -h` 查看参数。")
        try:
            summary = _read_text_file(summary_file) if summary_file else ""
            proposed = _read_text_file(proposed_file) if proposed_file else ""
            evidence = (json.loads(_read_text_file(evidence_file))
                        if evidence_file else {})
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取文件: {exc}", "检查文件路径与 JSON 语法。")
        _emit(_call("POST", "/api/v1/runtime-proposals", {
            "component_type": component_type, "component_key": component_key,
            "title": title, "summary": summary or title,
            "proposed_change_md": proposed or "待补充",
            "severity": severity, "evidence": evidence,
        }), json_out)
    elif action == "evidence":
        if not proposal_id or not evidence_file:
            _usage_error("runtime evidence 需要提案 id 与 --evidence-file",
                         "例如 `anvil runtime evidence RTP-... --evidence-file e.json`。")
        try:
            evidence = json.loads(_read_text_file(evidence_file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取证据 JSON: {exc}", "检查文件路径与 JSON 语法。")
        _emit(_call("POST", f"/api/v1/runtime-proposals/{proposal_id}/evidence",
                    {"evidence": evidence}), json_out)
    elif action == "export":
        if not proposal_id:
            _usage_error("runtime export 需要提案 id", "例如 `anvil runtime export RTP-...`。")
        _emit(_call("POST", f"/api/v1/runtime-proposals/{proposal_id}/export"), json_out)
    else:
        _usage_error(f"unknown runtime action: {action}",
                     "可用动作: matrix/propose/evidence/proposals/show/export。")

@app.command("whoami")
def whoami_cmd(json_out: bool = typer.Option(False, "--json", help="输出 JSON")):
    """anvil whoami — self show 的别名（M1 出口命令）。"""
    _emit(_call("GET", "/api/v1/me"), json_out)
