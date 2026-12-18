"""Anvil CLI: local upgrade/eval commands (no running backend required)."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import typer

from .common import (
    app,
    _emit,
    _usage_error,
)

def _upgrade_backend():
    try:
        from anvil import config as backend_config
        from anvil import db as db_module
    except ImportError:
        _usage_error(
            "anvil upgrade 需要后端 anvil 包",
            "在安装了后端的 Python 环境中运行（如 dev/.venv），"
            "或设置 ANVIL_SQLITE_PATH 指向数据库。")
    return db_module, backend_config


def _upgrade_db_path(explicit: str | None, backend_config) -> Path:
    raw = (explicit or os.environ.get("ANVIL_SQLITE_PATH")
           or str(backend_config.SQLITE_PATH))
    return Path(raw).expanduser()


def _upgrade_read_version(db_module, path: Path) -> int | None:
    if not path.exists():
        return None
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return db_module.schema_version(conn)
    finally:
        conn.close()


def _upgrade_migration_report(db_module, path: Path) -> dict:
    """Read-only schema/migration report for CLI diagnostics."""
    try:
        report = db_module.migration_report(path)
    except Exception as exc:  # noqa: BLE001 —— corrupt/unreadable DB reported
        return {
            "state": "error", "migration_state": "error",
            "schema_version": db_module.SCHEMA_VERSION,
            "current_version": None,
            "target_version": getattr(
                db_module, "TARGET_SCHEMA_VERSION", db_module.SCHEMA_VERSION),
            "conversion_required": False,
            "conversion_status": "error",
            "applied": [], "pending": [], "failed": [],
            "error": str(exc),
        }
    summary_keys = (
        "state", "migration_state", "schema_version", "current_version",
        "database_schema_version", "target_version", "conversion_required",
        "conversion_status", "applied", "pending", "failed", "total",
    )
    return {key: report.get(key) for key in summary_keys}


def _upgrade_emit(payload: dict, as_json: bool, lines: list[str]) -> None:
    if as_json:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for line in lines:
            typer.echo(line)

@app.command(
    "upgrade",
    help="本地 schema 检查、备份、迁移与自检（不依赖后端已启动）。",
    epilog="""\b
示例:
  anvil upgrade --check
  anvil upgrade --backup
  anvil upgrade --migrate
  anvil upgrade --doctor --json
""",
)
def upgrade_cmd(
    check: bool = typer.Option(False, "--check", help="检查版本与待迁移状态"),
    backup: bool = typer.Option(False, "--backup", help="在线备份数据库"),
    migrate: bool = typer.Option(False, "--migrate", help="备份并应用迁移"),
    doctor: bool = typer.Option(False, "--doctor", help="完整性/版本/备份目录自检"),
    db: str = typer.Option(None, "--db", help="数据库路径；默认 ANVIL_SQLITE_PATH"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    actions = [check, backup, migrate, doctor]
    if sum(bool(x) for x in actions) > 1:
        _usage_error(
            "upgrade 一次只能选择一个动作",
            "例如 `anvil upgrade --check` 或 `anvil upgrade --migrate`。")
    if not any(actions):
        check = True
    db_module, backend_config = _upgrade_backend()
    path = _upgrade_db_path(db, backend_config)

    if check:
        try:
            current = _upgrade_read_version(db_module, path)
        except Exception as exc:  # noqa: BLE001 —— 本地库损坏/不可读
            typer.echo(f"error: 读取 schema 版本失败: {exc}", err=True)
            raise typer.Exit(1)
        expected = db_module.SCHEMA_VERSION
        target = getattr(
            db_module, "TARGET_SCHEMA_VERSION", db_module.SCHEMA_VERSION)
        newer = current is not None and current > expected
        pending = current is None or current < expected
        # v1.8x #227: v4 (or older) data still needs the offline v4 -> v5
        # conversion; report it even when the online schema is current.
        conversion_required = current is None or current < target
        conversion_status = (
            getattr(db_module, "V18X_CONVERSION_STATUS",
                    "requires-1.8x-conversion")
            if conversion_required else
            getattr(db_module, "V18X_CONVERSION_UP_TO_DATE", "up-to-date"))
        migration = _upgrade_migration_report(db_module, path)
        payload = {
            "command": "check", "db": str(path), "exists": path.exists(),
            "current_version": current, "expected_version": expected,
            "target_version": target,
            "pending": pending, "newer": newer,
            "conversion_required": conversion_required,
            "conversion_status": conversion_status,
            "migration_state": migration["state"],
            "migration": migration,
            "ok": not pending and not newer,
        }
        lines = [
            f"database: {path}",
            f"schema: current={current if current is not None else 'missing'} "
            f"expected={expected}",
            "status: "
            + ("newer than this build" if newer else
               "migration pending" if pending else "up to date"),
            f"conversion: {conversion_status} "
            f"(schema v{current if current is not None else '?'} -> v{target})",
            f"migrations: {migration['state']} "
            f"(applied={len(migration['applied'])}, "
            f"pending={len(migration['pending'])}, "
            f"failed={len(migration['failed'])})",
        ]
        _upgrade_emit(payload, json_out, lines)
        raise typer.Exit(0 if payload["ok"] else 3)

    if backup:
        if not path.exists():
            _usage_error("数据库不存在", f"检查路径: {path}")
        try:
            target = db_module.backup_database(path)
        except Exception as exc:  # noqa: BLE001 —— 备份失败必须显式失败
            typer.echo(f"error: 备份失败: {exc}", err=True)
            raise typer.Exit(1)
        _upgrade_emit(
            {"command": "backup", "db": str(path), "backup": str(target), "ok": True},
            json_out, [f"backup: {target}"])
        return

    if migrate:
        if not path.exists():
            _usage_error("数据库不存在", f"检查路径: {path}")
        before = _upgrade_read_version(db_module, path)
        try:
            conn = db_module.connect(str(path))
            try:
                current = db_module.schema_version(conn)
            finally:
                conn.close()
        except db_module.SchemaVersionError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(3)
        except Exception as exc:  # noqa: BLE001 —— 迁移失败已回滚
            typer.echo(f"error: 迁移失败: {exc}", err=True)
            raise typer.Exit(1)
        migration = _upgrade_migration_report(db_module, path)
        _upgrade_emit(
            {"command": "migrate", "db": str(path), "before": before,
             "current_version": current, "migration_state": migration["state"],
             "migration": migration, "ok": True},
            json_out, [f"schema: {before if before is not None else 'missing'} "
                       f"-> {current}",
                       f"migrations: {migration['state']}"])
        return

    if doctor:
        checks: list[dict] = []
        integrity = None
        current = None
        reconciliation = None
        migration = _upgrade_migration_report(db_module, path)
        if not path.exists():
            checks.append({"name": "database", "ok": False,
                           "detail": f"missing: {path}"})
        else:
            try:
                conn = sqlite3.connect(str(path))
                try:
                    integrity = str(conn.execute(
                        "PRAGMA integrity_check").fetchone()[0])
                finally:
                    conn.close()
                current = _upgrade_read_version(db_module, path)
                checks.append({
                    "name": "integrity", "ok": integrity == "ok",
                    "detail": integrity})
                expected = db_module.SCHEMA_VERSION
                pending = current is None or current < expected
                newer = current is not None and current > expected
                checks.append({
                    "name": "schema", "ok": not pending and not newer,
                    "detail": f"current={current} expected={expected}"})
                checks.append({
                    "name": "migrations",
                    "ok": migration["state"] == "up_to_date",
                    "detail": (
                        f"{migration['state']} applied={len(migration['applied'])} "
                        f"pending={len(migration['pending'])} "
                        f"failed={len(migration['failed'])}")})
                try:
                    from anvil.services import reconcile as reconcile_service
                    conn = sqlite3.connect(str(path))
                    conn.row_factory = sqlite3.Row
                    try:
                        reconciliation = reconcile_service.report(conn)
                    finally:
                        conn.close()
                    counts = reconciliation["counts"]
                    detail = ", ".join(
                        f"{k}={v}" for k, v in counts.items() if v)
                    checks.append({
                        "name": "reconciliation", "ok": reconciliation["ok"],
                        "detail": detail or "clean"})
                except Exception as exc:  # noqa: BLE001 —— 报告而非崩溃
                    checks.append({"name": "reconciliation", "ok": False,
                                   "detail": str(exc)})
            except Exception as exc:  # noqa: BLE001 —— 报告而非崩溃
                checks.append({"name": "database", "ok": False,
                               "detail": str(exc)})
        backups = path.parent / "backups"
        writable = os.access(
            backups if backups.exists() else path.parent, os.W_OK)
        checks.append({
            "name": "backups", "ok": writable,
            "detail": str(backups)})
        ok = all(c["ok"] for c in checks)
        payload = {
            "command": "doctor", "db": str(path), "ok": ok,
            "integrity": integrity, "current_version": current,
            "expected_version": db_module.SCHEMA_VERSION,
            "migration_state": migration["state"],
            "migration": migration,
            "backups_dir": str(backups), "checks": checks,
            "reconciliation": reconciliation,
        }
        lines = [f"{c['name']}: {'ok' if c['ok'] else 'FAIL'} · {c['detail']}"
                 for c in checks]
        _upgrade_emit(payload, json_out, lines)
        raise typer.Exit(0 if ok else 3)

def _planning_eval_backend():
    try:
        from anvil import config as backend_config
        from anvil import db as db_module
        from anvil.services import planning_eval as planning_eval_service
    except ImportError:
        _usage_error(
            "anvil eval planning 需要后端 anvil 包",
            "在安装了后端的 Python 环境中运行（如 dev/.venv），"
            "或设置 ANVIL_SQLITE_PATH 指向数据库。")
    return db_module, backend_config, planning_eval_service

@app.command(
    "eval",
    help="离线规划评测：snapshot/run/metrics（不调真实模型、不写生产 workflow）。",
    short_help="离线评测：planning snapshot|run|metrics",
    epilog="""\b
示例:
  anvil eval planning snapshot --label baseline
  anvil eval planning run --fixtures ./planning-fixtures
  anvil eval planning metrics --json
""",
)
def eval_cmd(
    action: str = typer.Argument("planning", help="评测域；目前仅 planning"),
    subaction: str = typer.Argument(
        "metrics", help="snapshot|run|metrics"),
    fixtures: str = typer.Option(
        None, "--fixtures", help="本地脱敏 fixture 文件或目录（JSON）"),
    suite: str = typer.Option(
        None, "--suite", help="复用 eval_suite 的隐藏 suite id"),
    label: str = typer.Option(
        "baseline", "--label", help="snapshot 的标签"),
    db: str = typer.Option(
        None, "--db", help="数据库路径；默认 ANVIL_SQLITE_PATH"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    """anvil eval planning <snapshot|run|metrics>"""
    if action != "planning":
        _usage_error(
            f"unknown eval domain: {action}",
            "目前只支持 `anvil eval planning ...`。")
    db_module, backend_config, planning_eval = _planning_eval_backend()

    if subaction == "snapshot":
        try:
            meta = planning_eval.snapshot(label)
        except planning_eval.PlanningEvalError as exc:
            _usage_error(str(exc), "标签使用字母/数字/._-，最多 64 字符。")
        _emit(meta, json_out)
        return

    if subaction not in ("run", "metrics"):
        _usage_error(
            f"unknown planning action: {subaction}",
            "可用动作: snapshot/run/metrics。运行 `anvil eval -h`。")

    path = _upgrade_db_path(db, backend_config)
    if not path.exists():
        _usage_error("数据库不存在", f"检查路径: {path}")
    conn = db_module.open_conn(str(path))
    try:
        if subaction == "metrics":
            _emit(planning_eval.production_metrics(conn), json_out)
            return
        if suite and fixtures:
            _usage_error(
                "run 不能同时使用 --suite 与 --fixtures",
                "隐藏 suite 用于回放记录好的草案；本地脱敏简报用 --fixtures。")
        try:
            if suite:
                cases = planning_eval.fixtures_from_suite(suite)
            elif fixtures:
                cases = planning_eval.load_fixtures(fixtures)
            else:
                cases = planning_eval.default_fixtures()
            report = planning_eval.evaluate(conn, cases)
        except planning_eval.PlanningEvalError as exc:
            _usage_error(str(exc), "检查 fixture JSON 形状与 suite id。")
        except ValueError as exc:
            # load_suite raises ValueError for missing/corrupt suites.
            _usage_error(f"无法加载 suite: {exc}", "检查 --suite 与 eval 目录。")
        run_id = planning_eval.record_run(conn, report)
        _emit({"eval_run_id": run_id, "report": report}, json_out)
    finally:
        conn.close()
