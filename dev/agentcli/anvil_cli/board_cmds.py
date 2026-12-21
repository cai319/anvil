"""Anvil CLI: plan-first workflow drafts."""
from __future__ import annotations

import json

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    AGENT_SLUG,
    HELP_CTX,
)

board_app = typer.Typer(help="工作流草案（计划先行）", context_settings=HELP_CTX)
app.add_typer(board_app, name="board")


@board_app.command("validate")
def board_validate(
    task: str = typer.Option(..., "--task", help="关联的主任务 id（通常为 $ANVIL_TASK_ID）"),
    tree_file: str = typer.Option(..., "--tree-file", help="工作流/角色建议 JSON 文件路径"),
    kind: str = typer.Option(
        "workflow", "--kind",
        help="workflow（步骤状态机）/ role_suggestion（角色建议）/ tasks（旧子任务树）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """提交前校验草案约束；通过后才允许 board draft 与 @human 评审。"""
    tree = json.loads(_read_text_file(tree_file))
    created_by = f"agent:{AGENT_SLUG}" if AGENT_SLUG else "human"
    out = _call("POST", "/api/v1/board/drafts/validate", {
        "tree": tree, "source_task": task, "created_by": created_by, "kind": kind,
    })
    if json_out:
        _emit(out, True)
    else:
        if out.get("planning_warnings"):
            typer.echo("草案结构校验通过（未写入）。提交前请核对以下提示。")
            for warning in out["planning_warnings"]:
                typer.echo(f"- {warning}")
        else:
            typer.echo("草案校验通过（未写入）。现在可以执行 anvil board draft。")
        summary = _template_binding_summary(tree)
        if summary:
            typer.echo(summary)


@board_app.command("draft")
def board_draft(
    task: str = typer.Option(..., "--task", help="关联的主任务 id（通常为 $ANVIL_TASK_ID）"),
    goal: str = typer.Option(..., "--goal", help="目标一句话"),
    tree_file: str = typer.Option(..., "--tree-file", help="工作流/子任务树 JSON 文件路径"),
    kind: str = typer.Option(
        "tasks", "--kind",
        help="workflow（步骤状态机）/ role_suggestion（角色建议）/ tasks（旧子任务树）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """planner 提交工作流草案（步骤/分工/依赖/审核门/反馈路径）。"""
    tree = json.loads(_read_text_file(tree_file))
    created_by = f"agent:{AGENT_SLUG}" if AGENT_SLUG else "human"
    out = _call("POST", "/api/v1/board/drafts", {
        "goal": goal, "tree": tree, "source_task": task, "created_by": created_by,
        "kind": kind,
    })
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"草案已创建：{out['id']}（pending，等待人工批准）")
        summary = _template_binding_summary(out.get("tree") or {})
        if summary:
            typer.echo(summary)


def _template_binding_summary(tree: dict) -> str:
    """Human-readable Meeple -> Role mapping for Template-layer drafts."""
    slots = [
        slot for slot in (tree.get("meeple_slots") or [])
        if isinstance(slot, dict) and str(slot.get("meeple_key") or "").strip()
    ]
    mapping = {
        str(key): str(value)
        for key, value in (tree.get("meeple_role_binding") or {}).items()
        if str(key).strip() and str(value).strip()
    }
    if not slots and not mapping:
        return ""
    parts = []
    seen = set()
    for slot in slots:
        key = str(slot["meeple_key"])
        seen.add(key)
        role = mapping.get(key)
        label = str(slot.get("label") or key)
        parts.append(f"{key}（{label}）→ {role or '未绑定'}")
    for key in sorted(set(mapping) - seen):
        parts.append(f"{key} → {mapping[key]}")
    return "Meeple→Role 绑定：" + "；".join(parts)


@board_app.command("drafts")
def board_drafts(
    task: str = typer.Option("", "--task", help="按关联任务过滤"),
    json_out: bool = typer.Option(False, "--json"),
):
    """列出工作流草案（Template 草案同时显示 Meeple→Role 绑定）。"""
    params = {"source_task": task} if task else None
    drafts = _call("GET", "/api/v1/board/drafts", params=params)
    if json_out:
        _emit(drafts, True)
        return
    if not drafts:
        typer.echo("（无草案）")
        return
    for d in drafts:
        src = d.get("source_task") or "-"
        kind = d.get("kind") or "tasks"
        typer.echo(
            f"{d['id']}  {d['status']:9s}  {kind:15s}  task={src}  "
            f"{d['goal']}  by={d['created_by']}")
        summary = _template_binding_summary(d.get("tree") or {})
        if summary:
            typer.echo("  " + summary)
