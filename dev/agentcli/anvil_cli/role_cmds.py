"""Anvil CLI: role list/export/import/propose/expand."""
from __future__ import annotations

import json
from pathlib import Path

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _client,
    _emit,
    _headers,
    _read_text_file,
    _usage_error,
    DEFAULT_TASK,
    HELP_CTX,
    TOKEN,
)
from .epilogs import (
    ROLE_EPILOG,
)

role_app = typer.Typer(help="角色（列出现有角色 / Agent 创建新 agent）",
                       context_settings=HELP_CTX, epilog=ROLE_EPILOG)
app.add_typer(role_app, name="role")


@role_app.command("list")
def role_list(json_out: bool = typer.Option(False, "--json")):
    """列出当前系统中的角色（slug、名称、状态、画像）。"""
    _emit(_call("GET", "/api/v1/roles"), json_out)


@role_app.command("gc")
def role_gc(
    slug: str = typer.Argument(..., help="角色 slug"),
    retention_days: int = typer.Option(
        None, "--retention-days", help="保留期（天），默认服务端配置"),
    limit: int = typer.Option(
        None, "--limit", help="单次最多回收的 manifest 数（有界）"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只报告，不删除"),
    json_out: bool = typer.Option(False, "--json"),
):
    """回收无引用的发布快照（human）；与 API 同一端点。"""
    body: dict = {"dry_run": dry_run}
    if retention_days is not None:
        body["retention_days"] = retention_days
    if limit is not None:
        body["limit"] = limit
    _emit(_call("POST", f"/api/v1/roles/{slug}/versions/gc", body), json_out)


@role_app.command("export")
def role_export_cmd(
    slug: str = typer.Argument(..., help="角色 slug"),
    version: int = typer.Option(..., "--version", help="版本号"),
    out: str = typer.Option(None, "--out", help="输出 zip 路径"),
    json_out: bool = typer.Option(False, "--json"),
):
    """导出角色@版本为 .anvil.zip（human）。"""
    if not TOKEN:
        _usage_error("未配置 Anvil token", "设置 ANVIL_TOKEN 或 ~/.config/Anvil/token。")
    target = Path(out or f"role-{slug}-v{version}.anvil.zip")
    with _client() as c:
        r = c.get(f"/api/v1/roles/{slug}/versions/{version}/export",
                  headers=_headers())
    if r.status_code >= 300:
        _emit({"error": r.text}, json_out)
        raise typer.Exit(1)
    target.write_bytes(r.content)
    _emit({"path": str(target), "bytes": len(r.content)}, json_out)


@role_app.command("import")
def role_import_cmd(
    file: str = typer.Argument(..., help=".anvil.zip 文件"),
    mode: str = typer.Option("new_role", "--mode", help="new_role|add_version"),
    slug: str = typer.Option(None, "--slug", help="目标 slug"),
    allow_charter_change: bool = typer.Option(False, "--allow-charter-change"),
    preview: bool = typer.Option(False, "--preview", help="只预览，不导入"),
    json_out: bool = typer.Option(False, "--json"),
):
    """导入角色@版本（human）；默认不自动启用/切换。"""
    if not TOKEN:
        _usage_error("未配置 Anvil token", "设置 ANVIL_TOKEN 或 ~/.config/Anvil/token。")
    path = Path(file)
    if not path.is_file():
        _usage_error(f"文件不存在: {file}", "检查路径。")
    data = {"mode": mode}
    if slug:
        data["slug"] = slug
    data["allow_charter_change"] = "true" if allow_charter_change else "false"
    endpoint = "/api/v1/roles/import/preview" if preview else "/api/v1/roles/import"
    with path.open("rb") as fh, _client() as c:
        r = c.post(endpoint, headers=_headers(),
                   files={"file": (path.name, fh, "application/zip")},
                   data=data)
    try:
        payload = r.json()
    except ValueError:
        payload = {"error": r.text}
    if r.status_code >= 300:
        _emit(payload, json_out)
        raise typer.Exit(1)
    _emit(payload, json_out)


@role_app.command("propose", epilog="""\b
roles.json:
  {"rationale":"缺少安全审计能力",
   "suggested_roles":[{"slug":"security-auditor","display_name":"安全审计员",
     "description":"负责代码安全审计","responsibilities":["审计代码"],
     "capabilities":{"security-audit":0.9}}]}

示例:
  anvil role propose --task $ANVIL_TASK_ID --file roles.json
  anvil role propose --task T-0001 --file roles.json --json

流程: 提案 @human → human 反馈/批准 → Cindy 执行 role expand 创建 → task assign 加入任务。
""")
def role_propose(
    file: str = typer.Option(..., "--file", help="角色提案 JSON 文件"),
    task: str = typer.Option(DEFAULT_TASK, "--task", help="关联任务 id"),
    goal: str = typer.Option(None, "--goal", help="提案目标一句话"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交新角色提案给 human；批准后再创建并加入任务。"""
    if not task:
        _usage_error("role propose 需要任务 id",
                     "传 --task <id> 或设置 ANVIL_TASK_ID。")
    try:
        payload = json.loads(_read_text_file(file))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取角色提案: {exc}",
                     "检查 --file 路径与 JSON 语法；格式见 `anvil role propose -h`。")
    if isinstance(payload, list):
        roles = payload
        rationale = goal or "角色追加提案"
    elif isinstance(payload, dict):
        roles = payload.get("suggested_roles") or payload.get("roles") or []
        rationale = goal or str(payload.get("rationale") or "角色追加提案")
    else:
        _usage_error("角色提案必须是 JSON 对象或数组",
                     "格式见 `anvil role propose -h`。")
    if not isinstance(roles, list) or not roles:
        _usage_error("角色提案缺少 suggested_roles",
                     "格式见 `anvil role propose -h`。")
    normalized = []
    for item in roles:
        if not isinstance(item, dict):
            _usage_error("suggested_roles 的每一项必须是对象",
                         "至少包含 slug 与 display_name。")
        slug = str(item.get("slug") or "").strip()
        display = str(item.get("display_name") or "").strip()
        if not slug or not display:
            _usage_error("每个角色需要 slug 与 display_name",
                         "格式见 `anvil role propose -h`。")
        normalized.append({**item, "slug": slug, "display_name": display})
    tree = {"apply_mode": "authorize", "rationale": rationale,
            "requested_assignees": [r["slug"] for r in normalized],
            "suggested_roles": normalized}
    draft = _call("POST", "/api/v1/board/drafts", {
        "goal": rationale, "source_task": task, "kind": "role_suggestion",
        "tree": tree,
    }) or {}
    draft_id = str(draft.get("id") or "")
    summary = "、".join(r["slug"] for r in normalized)
    _call("POST", f"/api/v1/tasks/{task}/mention", {
        "target": "human",
        # 草案本身是收件箱待办；这条只是告知，但当前 run 继续等审批。
        "park": True,
        "message": f"角色提案已提交（{summary}，draft {draft_id or '?'}）。"
                   "请审批或反馈；批准后再创建并加入任务。",
    })
    if json_out:
        _emit(draft, True)
    else:
        typer.echo(f"角色提案已提交：{draft_id or '?'}（{summary}），等待 human 审批。")
        typer.echo("批准后执行 role expand --slug <已批准 slug> 创建角色，再 task assign 加入任务。")


@role_app.command("expand")
def role_expand(
    brief: str = typer.Option(..., "--brief", help="新 agent 的一句话定位"),
    task: str = typer.Option(DEFAULT_TASK, "--task", help="关联任务 id（会通知 human）"),
    slug: str = typer.Option(None, "--slug",
                             help="提案中 human 已批准的角色 slug（多角色提案时必填）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """创建 human 已批准的新 agent（继承你的 runtime；每日配额有限）。"""
    payload = {"brief": brief, "task_id": task}
    if slug:
        payload["slug"] = slug
    out = _call("POST", "/api/v1/roles/expand", payload)
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"新 agent 已创建：{out['display_name']}（{out['slug']}）")
