"""Anvil CLI: human-confirmed migration for legacy stuck tasks (#294).

Offline operator command. Dry-run is the default; ``--apply`` requires an
explicit task-id whitelist. Nothing here is wired into the scheduler.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import typer

from .common import app, _usage_error


def _stuck_backend():
    try:
        from anvil import config as backend_config
        from anvil import db as db_module
        from anvil.services import stuck_tasks
    except ImportError:
        _usage_error(
            "anvil migrate-stuck-tasks 需要后端 anvil 包",
            "在安装了后端的 Python 环境中运行（如 dev/.venv）。")
    return db_module, backend_config, stuck_tasks


def _stuck_db_path(explicit: str | None, backend_config) -> Path:
    raw = (explicit or os.environ.get("ANVIL_SQLITE_PATH")
           or str(backend_config.SQLITE_PATH))
    return Path(raw).expanduser()


def _split_ids(repeated: list[str] | None, csv: str | None) -> list[str]:
    ids: list[str] = []
    for value in repeated or []:
        ids.extend(x.strip() for x in value.split(",") if x.strip())
    if csv:
        ids.extend(x.strip() for x in csv.split(",") if x.strip())
    return list(dict.fromkeys(ids))


def _line(item: dict, *, applied: bool) -> str:
    actions = (item.get("applied_actions") if applied
               else item.get("recommended_actions")) or []
    workflow = item.get("latest_workflow_status") or "none"
    reason = item.get("termination_reason") or "-"
    packets = ",".join(item.get("orphaned_packet_ids") or []) or "-"
    rejected = item.get("review_rejected_at") or "-"
    return (
        f"- {item['task_id']} [{item['status']}] {item['title']}\n"
        f"    workflow={item.get('latest_workflow_id') or '-'} "
        f"status={workflow} termination_reason={reason}\n"
        f"    orphaned_packets={packets} review_rejected_at={rejected}\n"
        f"    {'applied' if applied else 'recommended'}: "
        f"{', '.join(actions) if actions else 'none'}")


@app.command(
    "migrate-stuck-tasks",
    help="存量卡死任务修复：默认 dry-run；--apply 只改显式白名单任务（#294）。",
    epilog="""\b
示例:
  anvil migrate-stuck-tasks --db data/anvil.db
  anvil migrate-stuck-tasks --db data/anvil.db --json
  anvil migrate-stuck-tasks --db data/anvil.db --apply --task-id T-123
  anvil migrate-stuck-tasks --db data/anvil.db --apply --task-ids T-123,T-456
""",
)
def migrate_stuck_tasks_cmd(
    apply: bool = typer.Option(
        False, "--apply",
        help="执行白名单修复；默认只读 dry-run，不改任何状态"),
    task_id: list[str] = typer.Option(
        None, "--task-id", help="白名单任务 id；可重复，也可用逗号分隔"),
    task_ids: str = typer.Option(
        None, "--task-ids", help="逗号分隔的白名单任务 id"),
    db: str = typer.Option(
        None, "--db", help="数据库路径；默认 ANVIL_SQLITE_PATH"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    ids = _split_ids(task_id, task_ids)
    if apply and not ids:
        _usage_error(
            "--apply 需要显式白名单",
            "使用 --task-id ID（可重复）或 --task-ids A,B；先跑 dry-run 核对。")

    db_module, backend_config, stuck = _stuck_backend()
    path = _stuck_db_path(db, backend_config)
    if not path.exists():
        _usage_error(
            "数据库不存在",
            f"检查 --db 或 ANVIL_SQLITE_PATH；当前路径: {path}")

    conn = db_module.open_conn(str(path))
    try:
        current = db_module.schema_version(conn)
        if current != db_module.SCHEMA_VERSION:
            _usage_error(
                "数据库 schema 版本不匹配",
                f"current={current if current is not None else 'missing'} "
                f"expected={db_module.SCHEMA_VERSION}；先运行 "
                "`anvil upgrade --migrate`（或 v4 库用 `anvil migrate-1.8x`）。")
        backup = None
        if apply:
            # Migration principle: backup before any state change. Refuse to
            # apply if the online backup cannot be written.
            try:
                backup = db_module.backup_database(str(path))
            except Exception as exc:  # noqa: BLE001 —— 备份失败必须显式失败
                typer.echo(f"error: 备份失败，拒绝执行: {exc}", err=True)
                raise typer.Exit(1)
            try:
                items = stuck.apply(conn, ids)
            except stuck.UnknownTasksError as exc:
                _usage_error(
                    "白名单包含不存在的任务: " + ", ".join(exc.task_ids),
                    "先用 dry-run 确认任务 id；本次未写入任何变更。")
            mode = "apply"
        else:
            items = stuck.report(conn)
            mode = "dry-run"
    finally:
        conn.close()

    payload = {
        "command": "migrate-stuck-tasks",
        "mode": mode,
        "db": str(path),
        "backup": str(backup) if backup else None,
        "items": items,
    }
    if json_out:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    applied = mode == "apply"
    typer.echo(f"migrate-stuck-tasks: {mode}")
    typer.echo(f"database: {path}")
    if backup:
        typer.echo(f"backup: {backup}")
    if not items:
        typer.echo("no stuck tasks found")
        return
    for item in items:
        typer.echo(_line(item, applied=applied))
