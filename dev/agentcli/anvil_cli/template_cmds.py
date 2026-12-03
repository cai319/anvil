"""Anvil CLI: v2 workflow-template validate/create commands."""
from __future__ import annotations

import json

import typer

from .common import (
    HELP_CTX,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    _usage_error,
    app,
)

template_app = typer.Typer(
    help="Workflow Template v2（Meeple / Logical Step）",
    context_settings=HELP_CTX)
app.add_typer(template_app, name="template")


@template_app.command("validate")
def template_validate(
    file: str = typer.Option(..., "--file", help="v2 template JSON 文件"),
    json_out: bool = typer.Option(False, "--json"),
):
    """本地校验 v2 模板；有 error 时退出码 1。"""
    try:
        definition = json.loads(_read_text_file(file))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取模板文件: {exc}", "检查 --file 路径与 JSON 语法。")
    from anvil.services.template_v2 import validate_template_v2
    issues = validate_template_v2(definition)
    if json_out:
        _emit({"issues": issues}, True)
    else:
        for issue in issues:
            typer.echo(f"{issue['severity']}: {issue['message']}")
        if not issues:
            typer.echo("ok")
    if any(issue["severity"] == "error" for issue in issues):
        raise typer.Exit(1)


@template_app.command("create")
def template_create(
    name: str = typer.Option(..., "--name", help="模板名称"),
    file: str = typer.Option(..., "--file", help="v2 template JSON 文件"),
    description: str = typer.Option("", "--description"),
    json_out: bool = typer.Option(False, "--json"),
):
    """创建 v2 模板草案（服务端校验）。"""
    try:
        definition = json.loads(_read_text_file(file))
    except (OSError, json.JSONDecodeError) as exc:
        _usage_error(f"无法读取模板文件: {exc}", "检查 --file 路径与 JSON 语法。")
    out = _call("POST", "/api/v1/workflow-templates", {
        "name": name,
        "description": description,
        "definition": definition,
    })
    if json_out:
        _emit(out, True)
    else:
        typer.echo(f"模板草案已创建：{out.get('id')}")
