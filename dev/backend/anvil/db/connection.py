"""Connection lifecycle, PRAGMAs, backup/restore for the SQLite state layer."""
from __future__ import annotations

import atexit
import os
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .constants import (
    SCHEMA_VERSION,
    SCHEMA_VERSION_KEY,
    TARGET_SCHEMA_VERSION,
    V18X_MIGRATE_COMMAND,
    ConversionRequiredError,
    SchemaVersionError,
    _set_setting,
    _setting,
    logger,
)
from . import schema
from .pool import ConnectionPool, PoolTimeoutError, PooledConnection
from .queries import count_legacy_failed_workflows

_DEFAULT_CACHE_SIZE = -2000  # 2 MiB page cache per connection
_DEFAULT_MMAP_SIZE = 0       # disabled by default (byte budget)
_DEFAULT_POOL_SIZE = 8
_DEFAULT_POOL_TIMEOUT_SECONDS = 2.0

# Serialize schema bootstrap/migration for the same database path within one
# process. ``connect`` re-runs the idempotent migration registry for repair
# semantics; without this lock concurrent threads can open the same fresh DB
# or run migrations against the same file and race on SQLite write locks.
_INIT_LOCKS_GUARD = threading.Lock()
_INIT_LOCKS: dict[str, list] = {}


def _init_lock_key(path: str) -> str:
    if path.startswith(":memory:") or path.startswith("file:"):
        return path
    try:
        return str(Path(path).expanduser().resolve())
    except OSError:  # pragma: no cover - defensive fallback
        return path


@contextmanager
def _path_init_lock(path: str):
    key = _init_lock_key(path)
    with _INIT_LOCKS_GUARD:
        entry = _INIT_LOCKS.get(key)
        if entry is None:
            entry = [threading.Lock(), 0]
            _INIT_LOCKS[key] = entry
        entry[1] += 1
        lock = entry[0]
    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _INIT_LOCKS_GUARD:
            entry = _INIT_LOCKS.get(key)
            if entry is not None:
                entry[1] -= 1
                if entry[1] <= 0:
                    _INIT_LOCKS.pop(key, None)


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
    close_pool(str(path))
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def _restore_database(path: Path, backup: Path) -> None:
    # 先复制到临时文件再原子替换，避免恢复过程中再次失败把原库删掉。
    close_pool(str(path))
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


def _env_int(name: str, attr: str, default: int) -> int:
    """Read an integer env override at call time, else the config attribute."""
    from .. import config as _config

    raw = os.environ.get(name)
    if raw is not None and str(raw).strip() != "":
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            logger.warning("invalid %s=%r; falling back to config", name, raw)
    try:
        return int(getattr(_config, attr, default))
    except (TypeError, ValueError):
        return int(default)


def _env_float(name: str, attr: str, default: float) -> float:
    from .. import config as _config

    raw = os.environ.get(name)
    if raw is not None and str(raw).strip() != "":
        try:
            return float(str(raw).strip())
        except (TypeError, ValueError):
            logger.warning("invalid %s=%r; falling back to config", name, raw)
    try:
        return float(getattr(_config, attr, default))
    except (TypeError, ValueError):
        return float(default)


def _sync_level() -> str:
    from .. import config as _config

    sync = str(os.environ.get("ANVIL_SQLITE_SYNC")
               or getattr(_config, "SQLITE_SYNC", "NORMAL") or "NORMAL").upper()
    if sync not in _SQLITE_SYNC_LEVELS:
        logger.warning("invalid ANVIL_SQLITE_SYNC=%r; using NORMAL", sync)
        return "NORMAL"
    return sync


def connection_pragma_settings() -> dict:
    """Resolved connection-level PRAGMA values (env override, then config)."""
    cache_size = _env_int("ANVIL_SQLITE_CACHE_SIZE", "SQLITE_CACHE_SIZE",
                          _DEFAULT_CACHE_SIZE)
    mmap_size = max(0, _env_int("ANVIL_SQLITE_MMAP_SIZE", "SQLITE_MMAP_SIZE",
                                _DEFAULT_MMAP_SIZE))
    return {
        "synchronous": _sync_level(),
        "cache_size": cache_size,
        "mmap_size": mmap_size,
    }


def _apply_connection_pragmas(conn: sqlite3.Connection, path: str) -> None:
    """应用连接级 PRAGMA（每次连接都要设置）。

    ``journal_mode`` 是库级持久属性，刻意不在这里设置：它只在 ``connect``
    初始化时切换一次，避免每个请求连接都重复写库头。WAL 下默认
    ``synchronous=NORMAL``（可配 ``ANVIL_SQLITE_SYNC=FULL``）减少 commit fsync；
    ``cache_size`` / ``mmap_size`` 默认走小缓存 + 关闭 mmap（#446 内存边界），
    可用 ``ANVIL_SQLITE_CACHE_SIZE`` / ``ANVIL_SQLITE_MMAP_SIZE`` 回滚。
    """
    settings = connection_pragma_settings()
    conn.execute(f"PRAGMA synchronous={settings['synchronous']};")
    conn.execute(f"PRAGMA cache_size={settings['cache_size']};")
    if path != ":memory:":
        conn.execute(f"PRAGMA mmap_size={settings['mmap_size']};")


def _apply_slow_sql_tracer(conn: sqlite3.Connection) -> None:
    # 慢 SQL 诊断默认关闭（ANVIL_SLOW_SQL_MS>0 才安装），供本地基准定位。
    from .. import config as _config
    slow_sql_ms = float(getattr(_config, "SLOW_SQL_MS", 0.0) or 0.0)
    if slow_sql_ms > 0:
        install_slow_sql_tracer(conn, slow_sql_ms)
    else:
        # Pooled connections may have carried an older tracer (or the caller's
        # test callback); reset so a lease starts from a clean connection.
        try:
            sqlite3.Connection.set_trace_callback(conn, None)
        except sqlite3.Error:
            pass


def _raw_connect(path: str, *,
                 factory: type[sqlite3.Connection] | None = None
                 ) -> sqlite3.Connection:
    # FastAPI 同步依赖的 setup 与端点可能跑在不同线程池 worker，
    # 同一请求内跨线程顺序使用（无并发），需 check_same_thread=False 避免误报。
    kwargs: dict = {"check_same_thread": False}
    if factory is not None:
        kwargs["factory"] = factory
    conn = sqlite3.connect(path, **kwargs)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    _apply_connection_pragmas(conn, path)
    _apply_slow_sql_tracer(conn)
    return conn


def _pool_enabled() -> bool:
    from .. import config as _config
    raw = os.environ.get("ANVIL_DB_POOL")
    if raw is not None and str(raw).strip() != "":
        return str(raw).strip().lower() not in ("0", "false", "no", "off")
    return bool(getattr(_config, "DB_POOL_ENABLED", True))


def _pool_settings() -> tuple[int, float]:
    size = _env_int("ANVIL_DB_POOL_SIZE", "DB_POOL_SIZE",
                    _DEFAULT_POOL_SIZE)
    timeout = _env_float("ANVIL_DB_POOL_TIMEOUT_SECONDS",
                         "DB_POOL_TIMEOUT_SECONDS",
                         _DEFAULT_POOL_TIMEOUT_SECONDS)
    return max(1, size), max(0.0, timeout)


def _is_ephemeral_db(path: str) -> bool:
    """In-memory/temp databases must not be shared through the pool."""
    text = str(path or "")
    return (not text or text.startswith(":memory:")
            or text.startswith("file::memory:") or "mode=memory" in text)


def _create_pooled_connection(path: str) -> PooledConnection:
    conn = _raw_connect(path, factory=PooledConnection)
    assert isinstance(conn, PooledConnection)
    conn._base_isolation_level = conn.isolation_level
    conn._path = path
    try:
        st = os.stat(path)
        conn._file_identity = (int(st.st_dev), int(st.st_ino))
    except OSError:
        conn._file_identity = None
    return conn


def _configure_pooled_connection(conn: PooledConnection, path: str) -> None:
    """Re-apply runtime configuration whenever a lease is handed out.

    A prior caller may have changed row_factory / isolation level / connection
    PRAGMAs; reset the connection-level contract before handing out the lease.
    """
    conn.row_factory = sqlite3.Row
    if hasattr(conn, "_base_isolation_level"):
        conn.isolation_level = conn._base_isolation_level
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    _apply_connection_pragmas(conn, path)
    _apply_slow_sql_tracer(conn)


def _validate_pooled_connection(conn: PooledConnection, path: str) -> bool:
    if conn._file_identity is None:
        return False
    try:
        st = os.stat(path)
    except OSError:
        return False
    return (int(st.st_dev), int(st.st_ino)) == conn._file_identity


_POOL = ConnectionPool(
    create_fn=_create_pooled_connection,
    configure_fn=_configure_pooled_connection,
    settings_fn=_pool_settings,
    validate_fn=_validate_pooled_connection,
)
atexit.register(_POOL.close_all)


def pool_stats() -> dict:
    """Process-wide connection pool snapshot for diagnostics/metrics."""
    stats = _POOL.stats()
    pragmas = connection_pragma_settings()
    stats.update({
        "enabled": _pool_enabled(),
        "cache_size": pragmas["cache_size"],
        "mmap_size_bytes": pragmas["mmap_size"],
        "synchronous": pragmas["synchronous"],
    })
    return stats


def close_pool(path: str | None = None) -> int:
    """Close idle pooled connections (optionally only for one path).

    A full close (``path is None``) also resets cumulative pool diagnostics so
    callers that close the process pool observe a clean baseline. A
    path-scoped close leaves cumulative counters intact for process metrics.
    """
    closed = _POOL.close_idle(path)
    if path is None:
        _POOL.reset_stats()
    return closed


def _conversion_required(path: str, current: int | None) -> ConversionRequiredError:
    seen = "missing" if current is None else f"schema.version={current}"
    return ConversionRequiredError(
        f"database {path} uses the pre-v1.8x schema ({seen}). This Anvil "
        f"build only opens schema v{SCHEMA_VERSION}; online v4 -> v5 migration "
        "is intentionally disabled. Convert a copy offline first:\n"
        f"  {V18X_MIGRATE_COMMAND}\n"
        "The source database is left untouched. Then point ANVIL_SQLITE_PATH "
        "(or --db) at the new v5 file. v5 databases cannot be opened by 1.7x.",
        current_version=current, path=path)


def connect(path: str) -> sqlite3.Connection:
    """建库（含建表）。仅在 create_app 时调用一次，建表后即关。

    - 新库/空库：直接按当前版本（v5）初始化。
    - 已存在且 schema.version 低于 v5（包括无版本键的旧库）：**失败关闭**，
      抛出 :class:`ConversionRequiredError`，不做在线迁移/备份/写入。
    - 数据库版本高于代码版本：启动前拒绝，不执行任何 schema 写入。
    - 初始化失败：清理本次新建的半成品库文件后拒绝启动。
    """
    with _path_init_lock(path):
        return _connect_locked(path)


def _connect_locked(path: str) -> sqlite3.Connection:
    target = None if path == ":memory:" else Path(path)
    if target is not None:
        close_pool(str(path))
    existed = bool(
        target is not None and target.exists() and target.stat().st_size > 0)
    conn = _raw_connect(path)
    try:
        current = schema_version(conn)
        if current is not None and current > SCHEMA_VERSION:
            raise SchemaVersionError(
                f"database schema version {current} is newer than this "
                f"Anvil build ({SCHEMA_VERSION}); upgrade Anvil or use a "
                "matching database backup")
        if current is not None and current < SCHEMA_VERSION:
            raise _conversion_required(path, current)
        if current is None and existed:
            # A non-empty database without a version key predates versioned
            # migrations; it must go through the same offline conversion.
            raise _conversion_required(path, None)
        if not existed:
            # #452: new databases use incremental auto-vacuum so retention
            # maintenance reclaims free pages without repeated full VACUUMs.
            # Must be set before WAL/tables are created (SQLite requirement).
            try:
                conn.execute("PRAGMA auto_vacuum=INCREMENTAL").fetchall()
            except sqlite3.OperationalError:
                pass
        if path != ":memory:":
            # journal_mode 是库级持久属性：只在初始化时切换 WAL 一次；
            # 请求连接（open_conn）不再重复设置。放在版本守卫之后，确保旧库
            # 在失败关闭前不会被写入任何 schema/头部状态。
            conn.execute("PRAGMA journal_mode=WAL;")
        try:
            # Already-initialized v5 databases skip the full migration pass:
            # every migration is still declared in the registry, but re-running
            # repair-capable migrations on every connection would take write
            # locks and can race concurrent connects with SQLITE_BUSY_SNAPSHOT.
            # New databases, deleted markers and failed runs still initialize.
            report = schema.migration_report(conn) if current is not None else None
            if current is None or (report and report.get("state") != "up_to_date"):
                # Serialize concurrent initializations: without a write lock
                # first, two connections that read schema_version then write
                # can fail immediately with SQLITE_BUSY_SNAPSHOT in WAL mode.
                conn.execute("BEGIN IMMEDIATE")
                schema.init_schema(conn)
                legacy_failed = count_legacy_failed_workflows(conn)
                if legacy_failed:
                    logger.warning(
                        "found %d workflow row(s) with non-existent status='failed'; "
                        "reads alias them to 'terminated' (no rewrite)", legacy_failed)
                _set_setting(conn, SCHEMA_VERSION_KEY, str(SCHEMA_VERSION))
                conn.commit()
                report = schema.migration_report(conn)
            logger.info(
                "schema ready: version=%s target=%s "
                "migration_state=%s applied=%d pending=%d failed=%d",
                SCHEMA_VERSION, TARGET_SCHEMA_VERSION,
                (report or {}).get("state"),
                len((report or {}).get("applied") or []),
                len((report or {}).get("pending") or []),
                len((report or {}).get("failed") or []))
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            conn.close()
            if target is not None and not existed:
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


def open_conn(path: str, *, pooled: bool = True) -> sqlite3.Connection:
    """Lease a request connection from the process-owned bounded pool (#446).

    For file databases this reuses warm connections returned by ``close()``;
    ``close()`` rolls back any unfinished transaction and returns the lease.
    In-memory/temp databases stay unpooled so each connection keeps its own
    isolated database, and ``ANVIL_DB_POOL=0`` rolls back to direct opens.

    ``pooled=False`` is reserved for long-lived background loops (scheduler):
    they get a dedicated bounded connection so a slow phase cannot occupy a
    slot needed by HTTP request bursts.
    """
    if not pooled or _is_ephemeral_db(path) or not _pool_enabled():
        return _raw_connect(path)
    return _POOL.acquire(path)
