"""Anvil CLI: read-only execution invariant audit (#468).

Opens the SQLite database in read-only mode (``?mode=ro``) so the audit can
never write business state, then prints the violating objects and reasons.
Exit codes: 0 clean, 3 violations found, 2 usage/schema error.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import typer

from .common import app, _usage_error


def _audit_backend():
    try:
        from anvil import config as backend_config
        from anvil import db as db_module
        from anvil.services import invariant_audit
    except ImportError:
        _usage_error(
            "anvil invariants 需要后端 anvil 包",
            "在安装了后端的 Python 环境中运行（如 dev/.venv）。")
    return db_module, backend_config, invariant_audit


def _audit_db_path(explicit: str | None, backend_config) -> Path:
    raw = (explicit or os.environ.get("ANVIL_SQLITE_PATH")
           or str(backend_config.SQLITE_PATH))
    return Path(raw).expanduser()


def _open_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing DB strictly read-only (no schema init, no writes)."""
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _violation_line(item: dict) -> str:
    scope = []
    if item.get("workflow_id"):
        scope.append(f"workflow={item['workflow_id']}")
    if item.get("task_id"):
        scope.append(f"task={item['task_id']}")
    where = f" ({', '.join(scope)})" if scope else ""
    return (f"- [{item['invariant']}] {item['object_type']}:"
            f"{item['object_id']}{where} — {item['reason']}")


@app.command(
    "invariants",
    help="只读执行不变量审计：输出违规对象与原因（不写业务状态，#468）。",
    epilog="""\b
示例:
  anvil invariants --db data/anvil.db
  anvil invariants --db data/anvil.db --json
  anvil invariants --db data/anvil.db --workflow-id W-123 --json
  anvil invariants --db data/anvil.db --task-id T-123
""",
)
def invariants_cmd(
    db: str = typer.Option(
        None, "--db", help="数据库路径；默认 ANVIL_SQLITE_PATH"),
    workflow_id: str = typer.Option(
        None, "--workflow-id", help="只审计指定 workflow"),
    task_id: str = typer.Option(
        None, "--task-id", help="只审计指定 task"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    db_module, backend_config, invariant_audit = _audit_backend()
    path = _audit_db_path(db, backend_config)
    if not path.exists():
        _usage_error(
            "数据库不存在",
            f"检查 --db 或 ANVIL_SQLITE_PATH；当前路径: {path}")

    try:
        conn = _open_readonly(path)
    except sqlite3.Error as exc:
        _usage_error("无法以只读方式打开数据库", f"{path}: {exc}")
    try:
        try:
            current = db_module.schema_version(conn)
        except Exception as exc:  # noqa: BLE001 —— 损坏/非 Anvil 数据库
            _usage_error("读取 schema 版本失败", f"{path}: {exc}")
        if current != db_module.SCHEMA_VERSION:
            _usage_error(
                "数据库 schema 版本不匹配",
                f"current={current if current is not None else 'missing'} "
                f"expected={db_module.SCHEMA_VERSION}；先运行 "
                "`anvil upgrade --migrate`（或 v4 库用 `anvil migrate-1.8x`）。")
        try:
            report = invariant_audit.audit(
                conn, workflow_id=workflow_id, task_id=task_id)
        except sqlite3.Error as exc:
            _usage_error("只读审计查询失败", f"{path}: {exc}")
    finally:
        conn.close()

    payload = {
        "command": "invariants",
        "mode": "read-only",
        "db": str(path),
        **report,
    }
    if json_out:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        status = "ok" if report["ok"] else (
            f"{report['total']} violation(s)")
        typer.echo(f"invariants: {status}")
        typer.echo(f"database: {path} (read-only)")
        typer.echo(f"checked_at: {report['checked_at']}")
        for item in report["violations"]:
            typer.echo(_violation_line(item))
    if not report["ok"]:
        raise typer.Exit(3)
