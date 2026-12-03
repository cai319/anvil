"""Agent Inbox：拉模式注意力管理（参照 raft）。

- 消息不直接 push 进 agent 上下文，而是可查询的 inbox 项；
- `check` 只读，不推进 cursor；`commit` 推进 cursor（两阶段/at-least-once）。
"""
from __future__ import annotations

import sqlite3

from ..util import jloads, now_iso


def _cycle_value(cycle_key: str | None) -> str:
    """'' = task-wide；其它 = cycle key。"""
    return str(cycle_key or "")


def _effective_cycle(cycle_key: str | None, slice_key: str | None) -> str | None:
    """输入归一：cycle_key 优先，未显式给出时退回旧 slice_key。"""
    return cycle_key if cycle_key is not None else slice_key


# 只读 cycle_key；NULLIF 把空串归一为 task-wide（cursor 以 '' 表示 task-wide）。
_EFFECTIVE_CYCLE = "NULLIF(cycle_key,'')"


def _activity_scope(cycle_key: str | None) -> tuple[str, list]:
    # 行内只读 cycle_key（旧行升级时已回填）。
    if cycle_key:
        return (f"AND ({_EFFECTIVE_CYCLE}=? OR {_EFFECTIVE_CYCLE} IS NULL)",
                [cycle_key])
    return (f"AND {_EFFECTIVE_CYCLE} IS NULL", [])


def _cursor(conn: sqlite3.Connection, role: str, task_id: str,
            slice_key: str | None = None, *,
            cycle_key: str | None = None) -> int:
    effective = _effective_cycle(cycle_key, slice_key)
    if _cycle_value(effective):
        match, params = f"{_EFFECTIVE_CYCLE}=?", [str(effective)]
    else:
        match, params = f"{_EFFECTIVE_CYCLE} IS NULL", []
    row = conn.execute(
        "SELECT last_activity_id FROM role_inbox_cursors "
        f"WHERE role_slug=? AND task_id=? AND {match}",
        (role, task_id, *params),
    ).fetchone()
    return int(row["last_activity_id"]) if row else 0


def _text(row) -> str:
    p = jloads(row["payload_json"], {})
    kind = row["kind"]
    if kind == "comment":
        return str(p.get("body", ""))
    if kind == "mention":
        return f"@{p.get('target', '')}: {p.get('message', '')}"
    if kind == "step":
        return f"步骤 {p.get('step', '')} → {p.get('status', '')}：{p.get('summary', '')}"
    return kind


def items(conn: sqlite3.Connection, role: str, task_id: str, limit: int = 30,
          slice_key: str | None = None, *,
          cycle_key: str | None = None) -> list[dict]:
    """cursor 之后、非自己发出的评论/@/步骤事件（按当前 cycle 过滤）。"""
    effective = _effective_cycle(cycle_key, slice_key)
    cur = _cursor(conn, role, task_id, cycle_key=effective)
    scope, scope_params = _activity_scope(effective)
    rows = conn.execute(
        """SELECT id, role_slug, kind, payload_json, created_at
             FROM activities
            WHERE task_id=? AND id>? AND (role_slug IS NULL OR role_slug<>?)
              """ + scope + """
              AND (
                    kind='comment'
                 OR kind='step'
                 OR (kind='mention' AND json_extract(payload_json, '$.target')=?)
              )
            ORDER BY id LIMIT ?""",
        (task_id, cur, role, *scope_params, role, limit),
    ).fetchall()
    return [{
        "id": r["id"], "role": r["role_slug"] or "system", "kind": r["kind"],
        "text": _text(r), "created_at": r["created_at"],
    } for r in rows]


def unread_count(conn: sqlite3.Connection, role: str, task_id: str,
                 slice_key: str | None = None, *,
                 cycle_key: str | None = None) -> int:
    effective = _effective_cycle(cycle_key, slice_key)
    cur = _cursor(conn, role, task_id, cycle_key=effective)
    scope, scope_params = _activity_scope(effective)
    row = conn.execute(
        """SELECT COUNT(*) AS n FROM activities
            WHERE task_id=? AND id>? AND (role_slug IS NULL OR role_slug<>?)
              """ + scope + """
              AND (
                    kind='comment'
                 OR kind='step'
                 OR (kind='mention' AND json_extract(payload_json, '$.target')=?)
              )""",
        (task_id, cur, role, *scope_params, role),
    ).fetchone()
    return int(row["n"])


def commit(conn: sqlite3.Connection, role: str, task_id: str, up_to: int,
           slice_key: str | None = None, *,
           cycle_key: str | None = None) -> int:
    """提交 cursor（只前进不回退）；cycle 与 task-wide 各自独立。"""
    effective = _effective_cycle(cycle_key, slice_key)
    value = _cycle_value(effective)
    cur = max(_cursor(conn, role, task_id, cycle_key=effective), int(up_to))
    updated_at = now_iso()
    conn.execute(
        "INSERT INTO role_inbox_cursors "
        "(role_slug, task_id, cycle_key, last_activity_id, updated_at) "
        "VALUES (?,?,?,?,?) ON CONFLICT(role_slug, task_id, cycle_key) DO UPDATE SET "
        "last_activity_id=excluded.last_activity_id, updated_at=excluded.updated_at",
        (role, task_id, value, cur, updated_at),
    )
    # v1.8x #211 shadow: explicit cursor row; old cycle cursor remains authoritative.
    from ..db.v18x_inbox import shadow_inbox_cursor
    shadow_inbox_cursor(
        conn, role_slug=role, task_id=task_id,
        cycle_key=effective or None, last_activity_id=cur,
        updated_at=updated_at)
    conn.commit()
    return cur
