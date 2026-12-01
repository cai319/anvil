"""Anvil CLI: ws status/diff and workspace/knowledge channel commands."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _fields_json,
    _usage_error,
    HELP_CTX,
)
from .epilogs import (
    WORKSPACE_EPILOG,
)

@app.command("ws")
def ws_cmd(
    action: str = typer.Argument("status"),
    ws_id: str = typer.Argument("0"),
    json_out: bool = typer.Option(False, "--json"),
):
    """anvil ws <status|diff>"""
    if action == "status":
        _emit(_call("GET", f"/api/v1/workspaces/{ws_id}/tree"), json_out)
    elif action == "diff":
        _emit(_call("GET", f"/api/v1/workspaces/{ws_id}/diff"), json_out)
    else:
        _usage_error(
            f"unknown ws action: {action}",
            "可用动作: status/diff；例如 `anvil ws status 0`。")

workspace_app = typer.Typer(help="频道（任务归属 + 知识作用域 + 资产）",
                            context_settings=HELP_CTX, epilog=WORKSPACE_EPILOG)
app.add_typer(workspace_app, name="workspace")
ws_knowledge_app = typer.Typer(help="频道知识卡（Agent 只能 propose，human 批准）",
                               context_settings=HELP_CTX, epilog="""\b
示例:
  anvil workspace knowledge list W-1 --status proposed
  anvil workspace knowledge propose W-1 --title "发布门禁" --tldr "P0 全过才可发布" \\
    --kind convention --authority normative
  anvil workspace knowledge approve W-1 K-1 --expected-version 1    # human
  anvil workspace knowledge harvest W-1 T-1
  anvil workspace knowledge review W-1

规则: Agent 写入为 proposed；approve 需要 human；harvest 只接受 done/closed 任务。
""")
workspace_app.add_typer(ws_knowledge_app, name="knowledge")

@workspace_app.command("list")
def workspace_list(json_out: bool = typer.Option(False, "--json")):
    """列出频道。"""
    _emit(_call("GET", "/api/v1/workspaces"), json_out)


@workspace_app.command("create")
def workspace_create(
    name: str = typer.Argument(...),
    repo: str = typer.Option(None, "--repo", help="频道默认/领域 repo"),
    knowledge_repo: str = typer.Option(None, "--knowledge-repo"),
    description: str = typer.Option(None, "--description"),
    json_out: bool = typer.Option(False, "--json"),
):
    """创建频道（human）。"""
    body = {"name": name}
    for key, value in (("repo", repo), ("knowledge_repo", knowledge_repo),
                       ("description", description)):
        if value:
            body[key] = value
    _emit(_call("POST", "/api/v1/workspaces", body), json_out)


@ws_knowledge_app.command("list")
def ws_knowledge_list(
    ws_id: str = typer.Argument(..., help="频道 id"),
    status: str = typer.Option(None, "--status"),
    kind: str = typer.Option(None, "--kind"),
    sort: str = typer.Option(None, "--sort", help="freshness"),
    json_out: bool = typer.Option(False, "--json"),
):
    params = {k: v for k, v in (("status", status), ("kind", kind), ("sort", sort)) if v}
    _emit(_call("GET", f"/api/v1/workspaces/{ws_id}/knowledge", params=params), json_out)


@ws_knowledge_app.command("propose")
def ws_knowledge_propose(
    ws_id: str = typer.Argument(..., help="频道 id"),
    title: str = typer.Option(..., "--title"),
    tldr: str = typer.Option(..., "--tldr"),
    kind: str = typer.Option(..., "--kind",
                             help="convention|decision|workflow|role_requirement|insight"),
    fields: str = typer.Option(None, "--fields", help="知识卡字段 JSON"),
    authority: str = typer.Option(None, "--authority", help="normative|reference"),
    tags: str = typer.Option(None, "--tags", help="逗号分隔"),
    source_task: str = typer.Option(None, "--source-task"),
    review_at: str = typer.Option(None, "--review-at", help="YYYY-MM-DD"),
    expires_at: str = typer.Option(None, "--expires-at"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交频道知识；Agent 写入为 proposed，human 写入为 approved。"""
    body = {"title": title, "tldr": tldr, "kind": kind, "fields": _fields_json(fields)}
    for key, value in (("authority", authority), ("source_task_id", source_task),
                       ("review_at", review_at), ("expires_at", expires_at)):
        if value:
            body[key] = value
    if tags:
        body["tags"] = [x.strip() for x in tags.split(",") if x.strip()]
    _emit(_call("POST", f"/api/v1/workspaces/{ws_id}/knowledge", body), json_out)


@ws_knowledge_app.command("approve")
def ws_knowledge_approve(
    ws_id: str = typer.Argument(..., help="频道 id"),
    knowledge_id: str = typer.Argument(..., help="知识卡 id"),
    expected_version: int = typer.Option(None, "--expected-version"),
    json_out: bool = typer.Option(False, "--json"),
):
    """批准知识卡（仅 human）。"""
    body = {}
    if expected_version is not None:
        body["expected_version"] = expected_version
    _emit(_call("POST", f"/api/v1/workspaces/{ws_id}/knowledge/{knowledge_id}/approve",
                body), json_out)


@ws_knowledge_app.command("harvest")
def ws_knowledge_harvest(
    ws_id: str = typer.Argument(..., help="频道 id"),
    task_id: str = typer.Argument(..., help="done/closed 任务 id"),
    json_out: bool = typer.Option(False, "--json"),
):
    """从终态任务收割知识（Agent 生成 proposed，human 可直接 approved）。"""
    _emit(_call("POST", f"/api/v1/workspaces/{ws_id}/knowledge/harvest",
                {"task_id": task_id}), json_out)


@ws_knowledge_app.command("review")
def ws_knowledge_review(
    ws_id: str = typer.Argument(..., help="频道 id"),
    json_out: bool = typer.Option(False, "--json"),
):
    """知识复盘：过期、复核到期、长期未命中、冲突未裁决。"""
    _emit(_call("GET", f"/api/v1/workspaces/{ws_id}/knowledge/review"), json_out)
