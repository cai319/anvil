"""Read/query helpers for the SQLite state layer."""
from __future__ import annotations

import sqlite3

from .constants import _has_column, logger


def count_legacy_failed_workflows(conn: sqlite3.Connection) -> int:
    """启动预检：统计仍是历史 `failed` 的 workflow 行。

    `failed` 从来不是 workflow 的真实状态（列注释只有 running|done|terminated）。
    历史脏数据不重写，由 ``workflow_payload`` 在读取时别名到 `terminated`；
    这里只计数并告警，便于运维发现旧库。
    """
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM workflows WHERE status='failed'").fetchone()
    return int(row["n"]) if row else 0

# --- slice_key → cycle_key expand（issue #98 / T41）--------------------------
# Expand 阶段：所有仍以 slice_key 为权威的表补一个兼容 cycle_key 列并回填；
# 写路径双写，读取用 COALESCE(cycle_key, slice_key) 回退。Contract（T46）之前
# 不删除 slice_key，也不改变公开字段名。
_SLICE_CYCLE_COMPAT_TABLES: tuple[tuple[str, str], ...] = (
    ("runs", "slice_key"),
    ("activities", "slice_key"),
    ("notes", "slice_key"),
    ("context_manifests", "slice_key"),
    ("role_inbox_cursors", "slice_key"),
    ("run_subagents", "slice_key"),
    ("tasks", "source_slice_key"),
    ("task_dispatches", "source_slice_key"),
    # 既有 expand 由更早的迁移负责；纳入回填与哨兵以保持单一清单。
    ("workflow_steps", "slice_key"),
    ("role_task_sessions", "slice_key"),
)


def _cycle_column(source: str) -> str:
    """slice_key 的兼容列名；派遣/委派用 source_ 前缀的孪生列。"""
    return "source_cycle_key" if source == "source_slice_key" else "cycle_key"


def backfill_slice_cycle_keys(conn: sqlite3.Connection) -> dict[str, int]:
    """把 legacy 行的 slice_key 回填到兼容 cycle_key 列（幂等，只填空值）。

    返回本次实际更新的行数（按表），便于迁移/测试断言。已双写的行不会被改写。
    """
    counts: dict[str, int] = {}
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        target = _cycle_column(source)
        if not _has_column(conn, table, target):
            continue
        cur = conn.execute(
            f"UPDATE {table} SET {target} = {source} "
            f"WHERE ({target} IS NULL OR {target}='') "
            f"AND {source} IS NOT NULL AND {source}<>''")
        if cur.rowcount:
            counts[table] = cur.rowcount
    # 旧 subagent 行可能连 slice_key 都没有：从父 run 的 cycle_key 补齐归属。
    if (_has_column(conn, "run_subagents", "cycle_key")
            and _has_column(conn, "runs", "cycle_key")):
        cur = conn.execute(
            "UPDATE run_subagents SET cycle_key = ("
            " SELECT r.cycle_key FROM runs r WHERE r.id = run_subagents.run_id) "
            "WHERE (cycle_key IS NULL OR cycle_key='') "
            "AND (slice_key IS NULL OR slice_key='') "
            "AND COALESCE((SELECT r.cycle_key FROM runs r "
            "              WHERE r.id = run_subagents.run_id),'')<>''")
        if cur.rowcount:
            counts["run_subagents"] = counts.get("run_subagents", 0) + cur.rowcount
    conn.commit()
    return counts


def missing_cycle_key_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """仍只有 slice_key、缺 cycle_key 的行数（按表）。"""
    counts: dict[str, int] = {}
    for table, source in _SLICE_CYCLE_COMPAT_TABLES:
        target = _cycle_column(source)
        if not _has_column(conn, table, target):
            continue
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM {table} "
            f"WHERE {source} IS NOT NULL AND {source}<>'' "
            f"AND ({target} IS NULL OR {target}='')").fetchone()
        n = int(row["n"]) if row is not None else 0
        if n:
            counts[table] = n
    return counts


def warn_missing_cycle_keys(conn: sqlite3.Connection) -> dict[str, int]:
    """启动哨兵：对未完成双写/回填的旧行告警（不阻断启动）。"""
    counts = missing_cycle_key_counts(conn)
    if counts:
        detail = ", ".join(f"{table}={n}" for table, n in counts.items())
        logger.warning(
            "slice/cycle expand incomplete: %d table(s) have slice_key without "
            "cycle_key: %s", len(counts), detail)
    return counts


def prefer_cycle_key(row) -> dict:
    """读取回退：优先 cycle_key，缺失时退回 slice_key（兼容旧行）。"""
    data = dict(row)
    if "slice_key" in data and not data.get("cycle_key"):
        data["cycle_key"] = data.get("slice_key")
    if "source_slice_key" in data and not data.get("source_cycle_key"):
        data["source_cycle_key"] = data.get("source_slice_key")
    return data


def prefer_cycle_sql(column: str = "slice_key", *, qualifier: str = "") -> str:
    """SQL 读取回退：优先 cycle_key，空值/缺失时退回兼容列（#100 / T43）。

    与 :func:`prefer_cycle_key` 同一语义，供直接以 SQL 读取带 ``cycle_key``
    的表时复用。``column`` 是可空兼容列名；``qualifier`` 用于 JOIN 中的表别名。
    """
    prefix = f"{qualifier}." if qualifier else ""
    return (f"COALESCE(NULLIF({prefix}cycle_key,''), "
            f"{prefix}{column})")
