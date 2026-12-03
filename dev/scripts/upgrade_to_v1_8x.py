#!/usr/bin/env python3
"""Interactively upgrade an Anvil v1.7x (schema v4) data directory to v1.8x (v5).

The only compatibility path is the offline converter. This script wraps it:

1. verify the source is a v4 database and no server is listening;
2. optionally back up the v4 database;
3. convert to a temporary v5 target with ``anvil migrate-1.8x``;
4. verify, reconcile and atomically replace the live database;
5. keep the v4 backup, or delete the original when the user chose no backup.

Source data (agents/, repos/, task-workspaces/) is never touched. Only
``anvil.db`` and its ``-wal``/``-shm`` companions are replaced.

Usage:
    python scripts/upgrade_to_v1_8x.py --data-dir /path/to/data
    python scripts/upgrade_to_v1_8x.py --data-dir /path/to/data --no-backup --yes
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION_KEY = "schema.version"
SOURCE_VERSION = 4
TARGET_VERSION = 5
DEFAULT_PORT = 7317
BACKUP_PREFIX = "anvil-v4-backup-"


class UpgradeError(RuntimeError):
    """A precondition or conversion step failed; nothing is swapped."""


def _connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def schema_version(path: Path) -> int | None:
    if not path.is_file():
        return None
    conn = _connect_ro(path)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key=?", (SCHEMA_VERSION_KEY,)
        ).fetchone()
        return int(row[0]) if row else None
    except (sqlite3.Error, TypeError, ValueError):
        return None
    finally:
        conn.close()


def backup_database(source: Path, target: Path) -> Path:
    """Consistent single-file backup (includes rows still in the WAL)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()
    return target


def checkpoint(path: Path) -> None:
    """Fold a target's WAL into the main file so one os.replace is enough."""
    if not path.is_file():
        return
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        companion = Path(str(path) + suffix)
        if companion.exists():
            companion.unlink()


def port_in_use(port: int = DEFAULT_PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def find_anvil(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    found = shutil.which("anvil")
    if found:
        return [found]
    # Source checkout fallback: scripts/ is under dev/, so agentcli is a sibling.
    agentcli = Path(__file__).resolve().parents[1] / "agentcli"
    if (agentcli / "anvil_cli" / "main.py").is_file():
        return [sys.executable, "-m", "anvil_cli.main"]
    raise UpgradeError(
        "找不到 anvil CLI；请安装 v1.8x agentcli 或用 --anvil-bin 指定路径")


def env_for_anvil(command: list[str]) -> dict[str, str]:
    env = dict(os.environ)
    paths: list[str] = []
    dev = Path(__file__).resolve().parents[1]
    # Source checkout: the installed anvil CLI still needs the backend package.
    if (dev / "backend" / "anvil").is_dir():
        paths.append(str(dev / "backend"))
    if len(command) > 2 and command[1] == "-m" and command[2].startswith("anvil_cli"):
        if (dev / "agentcli").is_dir():
            paths.append(str(dev / "agentcli"))
    if paths:
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = os.pathsep.join(
            [*paths, existing] if existing else paths)
    return env


def run_migration(command: list[str], source: Path, target: Path,
                  report: Path, quarantine: Path) -> None:
    args = [
        *command, "migrate-1.8x",
        "--from", str(source),
        "--to", str(target),
        "--report", str(report),
        "--quarantine", str(quarantine),
    ]
    try:
        proc = subprocess.run(
            args, env=env_for_anvil(command), capture_output=True, text=True)
    except OSError as exc:
        raise UpgradeError(f"无法执行迁移命令：{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise UpgradeError(f"迁移失败（exit {proc.returncode}）：{detail}")
    if schema_version(target) != TARGET_VERSION:
        raise UpgradeError("迁移完成但目标库不是 schema v5；已保留原库，未切换")


def _default_data_dirs() -> list[Path]:
    candidates: list[Path] = []
    sqlite_env = os.environ.get("ANVIL_SQLITE_PATH")
    if sqlite_env:
        candidates.append(Path(sqlite_env).expanduser().resolve().parent)
    data_env = os.environ.get("ANVIL_DATA_DIR")
    if data_env:
        candidates.append(Path(data_env).expanduser().resolve())
    candidates.append(Path.cwd() / "data")
    # Source checkout: <repo>/dev/scripts/../.. = <repo>
    candidates.append(Path(__file__).resolve().parents[2] / "data")
    return candidates


def resolve_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    if args.db:
        source = Path(args.db).expanduser().resolve()
        data_dir = source.parent
    elif args.data_dir:
        data_dir = Path(args.data_dir).expanduser().resolve()
        source = data_dir / "anvil.db"
    else:
        # One-command mode: use the explicit env var when present, else the
        # first conventional data directory that actually holds anvil.db.
        candidates = _default_data_dirs()
        sqlite_env = os.environ.get("ANVIL_SQLITE_PATH")
        if sqlite_env:
            source = Path(sqlite_env).expanduser().resolve()
            data_dir = source.parent
        else:
            source = next(
                (path / "anvil.db" for path in candidates
                 if (path / "anvil.db").is_file()),
                candidates[0] / "anvil.db")
            data_dir = source.parent
    if not source.is_file():
        raise UpgradeError(f"找不到 v1.7x 数据库：{source}")
    return data_dir, source


def choose_backup(args: argparse.Namespace) -> bool:
    """One interactive choice; everything else then runs without prompts."""
    if args.yes:
        return True if args.backup is None else args.backup
    if args.backup is not None:
        return args.backup
    if not sys.stdin.isatty():
        raise UpgradeError(
            "非交互环境请显式传 --yes 与 --backup/--no-backup")
    print("请选择升级方式：")
    print("  1) 备份 v1.7x 数据库后升级（推荐）")
    print("  2) 不备份；升级成功后删除原 v1.7x 数据库（不可恢复）")
    print("  q) 取消")
    choice = input("选择 [1]: ").strip().lower() or "1"
    if choice in ("q", "quit", "取消"):
        raise UpgradeError("已取消")
    if choice == "2":
        print("注意：v5 数据库不能再被 1.7x 打开，原库将被删除。",
              file=sys.stderr)
        return False
    return True


def install_target(source: Path, target: Path, work: Path) -> Path:
    """Replace the live DB with the verified v5 target, with rollback on error.

    The original file is first moved aside *inside the same filesystem*. Any
    failure after that point (including post-swap verification) restores it.
    The returned path still holds the original until the caller confirms the
    whole upgrade succeeded.
    """
    rollback = work / "original-live.db"
    os.replace(source, rollback)
    try:
        os.replace(target, source)
        for suffix in ("-wal", "-shm"):
            companion = Path(str(source) + suffix)
            if companion.exists():
                companion.unlink()
        if schema_version(source) != TARGET_VERSION:
            raise UpgradeError("切换后校验失败：目标库不是 schema v5")
    except Exception:
        # Never leave the user without the original database.
        try:
            if source.exists():
                source.unlink()
            for suffix in ("-wal", "-shm"):
                companion = Path(str(source) + suffix)
                if companion.exists():
                    companion.unlink()
            os.replace(rollback, source)
        except Exception as restore_exc:  # noqa: BLE001
            raise UpgradeError(
                "切换失败且自动恢复失败；原库保存在 "
                f"{rollback}，请手工恢复（{restore_exc}）") from restore_exc
        raise
    return rollback


def upgrade(args: argparse.Namespace) -> dict:
    data_dir, source = resolve_paths(args)
    print(f"Anvil v1.7x -> v1.8x 升级\n数据目录：{data_dir}\n数据库：{source}")
    if args.skip_running_check is False and port_in_use(args.port):
        raise UpgradeError(
            f"端口 {args.port} 上仍有 Anvil 服务在运行；请先停止服务，"
            "或确认无进程后加 --skip-running-check")
    current = schema_version(source)
    if current == TARGET_VERSION:
        raise UpgradeError(f"{source} 已经是 schema v5，无需升级")
    if current != SOURCE_VERSION:
        raise UpgradeError(
            f"{source} 的 schema.version={current}，本脚本只处理 v4（v1.7x）；"
            "更早版本请先用 1.7x 升级到 v4")

    backup = choose_backup(args)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = data_dir / f"{BACKUP_PREFIX}{stamp}.db" if backup else None
    report = data_dir / f"migrate-v5-report-{stamp}.json"
    quarantine = data_dir / f"migrate-v5-quarantine-{stamp}.json"
    work = Path(tempfile.mkdtemp(prefix=".v18x-upgrade-", dir=data_dir))
    target = work / "anvil.db"
    success = False
    keep_work = False
    try:
        if backup_path is not None:
            backup_database(source, backup_path)
            print(f"已备份 v1.7x 数据库：{backup_path}")
        else:
            print("未备份原数据库；成功升级后将删除 v1.7x 数据库。")

        command = find_anvil(args.anvil_bin)
        print(f"迁移中：{source} -> {target}")
        run_migration(command, source, target, report, quarantine)
        checkpoint(target)
        original = install_target(source, target, work)
        # The swap and post-swap verification succeeded. Only now may the
        # original be removed (no-backup choice).
        try:
            original.unlink()
        except OSError as exc:  # keep it rather than fail the upgrade
            keep_work = True
            print(f"提示：原库临时副本未能删除，保留在 {original}（{exc}）")
        success = True
    except Exception:
        # Never delete the original on any error. If install_target already
        # restored it, source is v4 again; otherwise it was never touched.
        print("升级失败：原 v1.7x 数据库未被删除。", file=sys.stderr)
        print(f"临时目录保留用于诊断：{work}", file=sys.stderr)
        raise
    finally:
        if success and not keep_work:
            shutil.rmtree(work, ignore_errors=True)

    print(f"升级完成：{source} 已是 schema v5。")
    print(f"迁移报告：{report}")
    print(f"隔离记录：{quarantine}")
    if backup_path is not None:
        print(f"原 v1.7x 备份：{backup_path}")
    else:
        print("原 v1.7x 数据库已删除（按你的选择）。")
    print("注意：v5 数据库不能再用 1.7x 打开；回滚请使用备份或 1.7x 数据目录。")
    return {
        "source": str(source),
        "backup": str(backup_path) if backup_path else None,
        "report": str(report),
        "quarantine": str(quarantine),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="把 Anvil v1.7x（schema v4）离线升级到 v1.8x（v5）")
    parser.add_argument("--data-dir", default="data",
                        help="数据目录（默认 ./data）")
    parser.add_argument("--db", help="直接指定 v1.7x 的 anvil.db 路径")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--backup", dest="backup", action="store_true",
                       help="升级前备份原数据库（默认）")
    group.add_argument("--no-backup", dest="backup", action="store_false",
                       help="不备份；升级成功后删除原数据库")
    parser.set_defaults(backup=None)
    parser.add_argument("--yes", "-y", action="store_true",
                        help="非交互确认（危险操作请配合 --backup/--no-backup）")
    parser.add_argument("--anvil-bin", help="anvil CLI 路径（默认自动查找）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="检查是否仍有服务监听的端口（默认 7317）")
    parser.add_argument("--skip-running-check", action="store_true",
                        help="跳过端口检查（确认服务已停止但端口被其他程序占用时）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        upgrade(args)
    except UpgradeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
