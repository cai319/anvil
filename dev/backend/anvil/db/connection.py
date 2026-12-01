"""Connection lifecycle, PRAGMAs, backup/restore for the SQLite state layer."""
from __future__ import annotations

import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from .constants import (
    SCHEMA_VERSION,
    SCHEMA_VERSION_KEY,
    SchemaVersionError,
    _set_setting,
    _setting,
    logger,
)
from . import schema
from .queries import count_legacy_failed_workflows


def schema_version(conn: sqlite3.Connection) -> int | None:
    """读取当前数据库 schema 版本；旧库没有版本键时返回 None。"""
    raw = _setting(conn, SCHEMA_VERSION_KEY)
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise SchemaVersionError(
            f"invalid {SCHEMA_VERSION_KEY} value: {raw!r}") from exc


def backup_database(path: str | Path) -> Path:
    """显式在线备份（CLI `anvil upgrade --backup`）；数据库必须已存在。"""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(str(target))
    conn = _raw_connect(str(target))
    try:
        return _backup_database(conn, target)
    finally:
        conn.close()


def _backup_database(conn: sqlite3.Connection, path: Path) -> Path:
    """迁移前在线备份；备份失败则拒绝迁移。"""
    backups = path.parent / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    try:
        backups.chmod(0o700)
    except OSError:
        pass
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = backups / f"anvil-pre-upgrade-{stamp}.db"
    dst = sqlite3.connect(str(target))
    try:
        conn.backup(dst)
    finally:
        dst.close()
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return target


def _remove_db_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def _restore_database(path: Path, backup: Path) -> None:
    # 先复制到临时文件再原子替换，避免恢复过程中再次失败把原库删掉。
    for suffix in ("-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass
    tmp = path.with_name(f".{path.name}.restore")
    try:
        shutil.copy2(backup, tmp)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    try:
        path.chmod(0o600)
    except OSError:
        pass


def install_slow_sql_tracer(conn: sqlite3.Connection, threshold_ms: float,
                            *, clock=None) -> bool:
    """v1.70 M0 dev-only slow-SQL diagnostic.

    SQLite's trace callback fires *after* the previous statement finished, so the
    delta between callbacks approximates that statement's wall time. Statements
    slower than ``threshold_ms`` are logged at WARNING. Returns whether a tracer
    was installed (``threshold_ms <= 0`` disables it).
    """
    try:
        threshold = float(threshold_ms)
    except (TypeError, ValueError):
        return False
    if threshold <= 0:
        return False
    tick = clock or time.perf_counter
    state = {"started": tick(), "sql": None}

    def _trace(sql: str) -> None:
        now = tick()
        previous = state["sql"]
        if previous is not None:
            elapsed_ms = (now - state["started"]) * 1000.0
            if elapsed_ms >= threshold:
                logger.warning("slow SQL %.1fms: %s", elapsed_ms, previous)
        state["sql"] = sql
        state["started"] = now

    conn.set_trace_callback(_trace)
    return True

_SQLITE_SYNC_LEVELS = {"OFF", "NORMAL", "FULL", "EXTRA"}


def _apply_connection_pragmas(conn: sqlite3.Connection, path: str) -> None:
    """应用连接级 PRAGMA（每次连接都要设置）。

    ``journal_mode`` 是库级持久属性，刻意不在这里设置：它只在 ``connect``
    初始化时切换一次，避免每个请求连接都重复写库头。WAL 下默认
    ``synchronous=NORMAL``（可配 ``ANVIL_SQLITE_SYNC=FULL``）减少 commit fsync；
    ``cache_size`` / ``mmap_size`` 降低热点页读写开销。
    """
    from .. import config as _config

    # 连接时读取 env，便于测试/运维在同一进程内切换；未设置时回落到启动配置。
    sync = str(os.environ.get("ANVIL_SQLITE_SYNC")
               or getattr(_config, "SQLITE_SYNC", "NORMAL") or "NORMAL").upper()
    if sync not in _SQLITE_SYNC_LEVELS:
        logger.warning("invalid ANVIL_SQLITE_SYNC=%r; using NORMAL", sync)
        sync = "NORMAL"
    conn.execute(f"PRAGMA synchronous={sync};")
    cache_size = int(getattr(_config, "SQLITE_CACHE_SIZE", -20000))
    conn.execute(f"PRAGMA cache_size={cache_size};")
    if path != ":memory:":
        mmap_size = max(0, int(getattr(_config, "SQLITE_MMAP_SIZE", 268435456)))
        conn.execute(f"PRAGMA mmap_size={mmap_size};")


def _raw_connect(path: str) -> sqlite3.Connection:
    # 每请求独立连接，但 FastAPI 同步依赖的 setup 与端点可能跑在不同线程池 worker，
    # 同一请求内跨线程顺序使用（无并发），需 check_same_thread=False 避免误报。
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    _apply_connection_pragmas(conn, path)
    # 慢 SQL 诊断默认关闭（ANVIL_SLOW_SQL_MS>0 才安装），供本地基准定位。
    from .. import config as _config
    slow_sql_ms = float(getattr(_config, "SLOW_SQL_MS", 0.0) or 0.0)
    if slow_sql_ms > 0:
        install_slow_sql_tracer(conn, slow_sql_ms)
    return conn


def connect(path: str) -> sqlite3.Connection:
    """建库/升级（含建表）。仅在 create_app 时调用一次，建表后即关。

    - 数据库版本高于代码版本：启动前拒绝，不执行任何 schema 写入。
    - 无版本/旧版本：先在线备份，再跑幂等迁移，成功后写回当前版本。
    - 迁移失败：恢复迁移前备份并拒绝启动。
    """
    target = None if path == ":memory:" else Path(path)
    existed = bool(
        target is not None and target.exists() and target.stat().st_size > 0)
    conn = _raw_connect(path)
    if path != ":memory:":
        # journal_mode 是库级持久属性：只在初始化时切换 WAL 一次；
        # 请求连接（open_conn）不再重复设置。
        conn.execute("PRAGMA journal_mode=WAL;")
    backup: Path | None = None
    try:
        current = schema_version(conn)
        if current is not None and current > SCHEMA_VERSION:
            raise SchemaVersionError(
                f"database schema version {current} is newer than this "
                f"Anvil build ({SCHEMA_VERSION}); upgrade Anvil or use a "
                "matching database backup")
        pending = current is None or current < SCHEMA_VERSION
        if pending and existed and target is not None:
            backup = _backup_database(conn, target)
        try:
            schema.init_schema(conn)
            legacy_failed = count_legacy_failed_workflows(conn)
            if legacy_failed:
                logger.warning(
                    "found %d workflow row(s) with non-existent status='failed'; "
                    "reads alias them to 'terminated' (no rewrite)", legacy_failed)
            if pending:
                _set_setting(conn, SCHEMA_VERSION_KEY, str(SCHEMA_VERSION))
                conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            conn.close()
            if backup is not None and target is not None:
                _restore_database(target, backup)
            elif target is not None and not existed:
                _remove_db_files(target)
            raise
        if target is not None:
            try:
                target.chmod(0o600)
            except OSError:
                pass
        return conn
    except BaseException:
        try:
            conn.close()
        except sqlite3.Error:
            pass
        raise


def open_conn(path: str) -> sqlite3.Connection:
    """每请求独立连接（不重建表）。避免跨线程共享同一个 connection。"""
    return _raw_connect(path)
