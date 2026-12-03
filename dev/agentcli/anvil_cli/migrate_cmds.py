"""Anvil CLI: offline v4 -> v5 migration (``anvil migrate-1.8x``, #238)."""
from __future__ import annotations

import json

import typer

from .common import app, _usage_error


def _migrate_backend():
    try:
        from anvil import db as db_module
    except ImportError:
        _usage_error(
            "anvil migrate-1.8x 需要后端 anvil 包",
            "在安装了后端的 Python 环境中运行（如 dev/.venv）。")
    return db_module


@app.command(
    "migrate-1.8x",
    help="离线 v4 -> v5 迁移：只读源库，写新库，歧义行隔离（不猜地址）。",
    epilog="""\b
示例:
  anvil migrate-1.8x --from anvil-v4.db --to anvil-v5.db
  anvil migrate-1.8x --from anvil-v4.db --to anvil-v5.db --dry-run \\
      --report migrate-report.json --quarantine migrate-quarantine.json
""",
)
def migrate_1_8x_cmd(
    source: str = typer.Option(..., "--from", help="v4 源数据库（只读）"),
    target: str = typer.Option(..., "--to", help="v5 目标数据库"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="只分析并写报告，不创建/修改目标库"),
    report: str = typer.Option(
        None, "--report", help="迁移报告 JSON 输出路径"),
    quarantine: str = typer.Option(
        None, "--quarantine", help="歧义行隔离清单 JSON 输出路径"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    db_module = _migrate_backend()
    try:
        summary = db_module.migrate_offline(
            source, target, dry_run=dry_run,
            report_path=report, quarantine_path=quarantine)
    except db_module.MigrationError as exc:
        _usage_error(str(exc), "检查 --from/--to 路径与源库 schema 版本。")
    except Exception as exc:  # noqa: BLE001 —— 离线迁移必须显式失败
        typer.echo(f"error: 迁移失败: {exc}", err=True)
        raise typer.Exit(1)

    if json_out:
        typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    mode = "dry-run" if dry_run else "applied"
    typer.echo(f"migration: {mode}")
    typer.echo(f"source: {summary['source']}")
    typer.echo(f"target: {summary['target']} (v5)")
    for name, count in summary["counts"].items():
        planned = count["planned"]
        written = count.get("written")
        suffix = f" written={written}" if written is not None else ""
        typer.echo(f"  {name}: planned={planned}{suffix}")
    typer.echo(f"quarantined: {summary['quarantined']}")
    if report:
        typer.echo(f"report: {report}")
    if quarantine:
        typer.echo(f"quarantine: {quarantine}")
