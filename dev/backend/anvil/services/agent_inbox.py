"""Agent Inbox：拉模式注意力管理（参照 raft）。

- 消息不直接 push 进 agent 上下文，而是可查询的 inbox 项；
- `check` 只读，不推进 cursor；`commit` 推进 cursor（两阶段/at-least-once）。
"""
from __future__ import annotations

import sqlite3

from ..util import jloads, now_iso


def _slice_viewer(role: str, task_id: str, slice_id: str,
                  cycle_key: str | None):
    from .visibility import ViewerScope
    return ViewerScope(task_id=task_id, role_slug=role, slice_id=slice_id,
                       cycle_key=cycle_key or None)


def _slice_cursor(conn: sqlite3.Connection, role: str, slice_id: str) -> int:
    """Per-Slice inbox cursor (#222).

    Reads the explicit ``context_inbox_cursors`` slice row. A slice cursor is
    independent from every sibling slice and from the legacy cycle cursor.
    """
    from ..db.v18x_inbox import ensure_inbox_expand
    ensure_inbox_expand(conn)
    row = conn.execute(
        "SELECT last_activity_id FROM context_inbox_cursors "
        "WHERE role_slug=? AND scope='slice' AND slice_id=?",
        (role, slice_id)).fetchone()
    return int(row["last_activity_id"]) if row else 0


def _slice_where(role: str, task_id: str, slice_id: str,
                 cycle_key: str | None) -> tuple[str, list]:
    from .visibility import activity_where
    return activity_where(_slice_viewer(role, task_id, slice_id, cycle_key))


# 只读 cycle_key；NULLIF 把空串归一为 task-wide（cursor 以 '' 表示 task-wide）。
_EFFECTIVE_CYCLE = "NULLIF(cycle_key,'')"


def _activity_scope(cycle_key: str | None) -> tuple[str, list]:
    # 行内只读 cycle_key（旧行升级时已回填）。
    if cycle_key:
        return (f"AND ({_EFFECTIVE_CYCLE}=? OR {_EFFECTIVE_CYCLE} IS NULL)",
                [cycle_key])
    return (f"AND {_EFFECTIVE_CYCLE} IS NULL", [])


def _cycle_cursor(conn: sqlite3.Connection, role: str, task_id: str,
                  cycle_key: str | None) -> int:
    """Canonical cycle/task cursor from ``context_inbox_cursors`` (#240).

    The legacy ``role_inbox_cursors`` table is migration-only; active reads and
    writes go through the explicit cursor table.
    """
    from ..db.v18x_inbox import ensure_inbox_expand
    ensure_inbox_expand(conn)
    if cycle_key:
        row = conn.execute(
            "SELECT last_activity_id FROM context_inbox_cursors "
            "WHERE role_slug=? AND task_id=? AND scope='cycle' AND cycle_key=?",
            (role, task_id, str(cycle_key))).fetchone()
    else:
        row = conn.execute(
            "SELECT last_activity_id FROM context_inbox_cursors "
            "WHERE role_slug=? AND task_id=? AND scope='task'",
            (role, task_id)).fetchone()
    return int(row["last_activity_id"]) if row else 0


def _cursor(conn: sqlite3.Connection, role: str, task_id: str, *,
            cycle_key: str | None = None,
            slice_id: str | None = None) -> int:
    if slice_id:
        return _slice_cursor(conn, role, slice_id)
    return _cycle_cursor(conn, role, task_id, cycle_key)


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
          *,
          cycle_key: str | None = None,
          slice_id: str | None = None) -> list[dict]:
    """cursor 之后、非自己发出的评论/@/步骤事件。

    ``slice_id`` 存在时走 per-Slice cursor + visibility 投影：兄弟 Slice 的
    原始消息不会进入（spec §4.8）。否则按 canonical cycle/task cursor 读取。
    """
    effective = cycle_key
    if slice_id:
        cur = _slice_cursor(conn, role, slice_id)
        where, where_params = _slice_where(role, task_id, slice_id, effective)
        rows = conn.execute(
            """SELECT id, role_slug, kind, payload_json, created_at
                 FROM activities
                WHERE id>? AND (role_slug IS NULL OR role_slug<>?)
                  AND """ + where + """
                  AND (
                        kind='comment'
                     OR kind='step'
                     OR (kind='mention' AND EXISTS (
                            SELECT 1 FROM mention_deliveries md
                             WHERE md.activity_id=activities.id
                               AND md.role_slug=?
                               AND md.state IN ('pending','notified','woken')))
                  )
                ORDER BY id LIMIT ?""",
            (cur, role, *where_params, role, limit),
        ).fetchall()
        return [{
            "id": r["id"], "role": r["role_slug"] or "system", "kind": r["kind"],
            "text": _text(r), "created_at": r["created_at"],
        } for r in rows]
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
                 OR (kind='mention' AND EXISTS (
                        SELECT 1 FROM mention_deliveries md
                         WHERE md.activity_id=activities.id
                           AND md.role_slug=?
                           AND md.state IN ('pending','notified','woken')))
              )
            ORDER BY id LIMIT ?""",
        (task_id, cur, role, *scope_params, role, limit),
    ).fetchall()
    return [{
        "id": r["id"], "role": r["role_slug"] or "system", "kind": r["kind"],
        "text": _text(r), "created_at": r["created_at"],
    } for r in rows]


def unread_count(conn: sqlite3.Connection, role: str, task_id: str,
                 *,
                 cycle_key: str | None = None,
                 slice_id: str | None = None) -> int:
    effective = cycle_key
    if slice_id:
        cur = _slice_cursor(conn, role, slice_id)
        where, where_params = _slice_where(role, task_id, slice_id, effective)
        row = conn.execute(
            """SELECT COUNT(*) AS n FROM activities
                WHERE id>? AND (role_slug IS NULL OR role_slug<>?)
                  AND """ + where + """
                  AND (
                        kind='comment'
                     OR kind='step'
                     OR (kind='mention' AND EXISTS (
                            SELECT 1 FROM mention_deliveries md
                             WHERE md.activity_id=activities.id
                               AND md.role_slug=?
                               AND md.state IN ('pending','notified','woken')))
                  )""",
            (cur, role, *where_params, role),
        ).fetchone()
        return int(row["n"])
    cur = _cursor(conn, role, task_id, cycle_key=effective)
    scope, scope_params = _activity_scope(effective)
    row = conn.execute(
        """SELECT COUNT(*) AS n FROM activities
            WHERE task_id=? AND id>? AND (role_slug IS NULL OR role_slug<>?)
              """ + scope + """
              AND (
                    kind='comment'
                 OR kind='step'
                 OR (kind='mention' AND EXISTS (
                        SELECT 1 FROM mention_deliveries md
                         WHERE md.activity_id=activities.id
                           AND md.role_slug=?
                           AND md.state IN ('pending','notified','woken')))
              )""",
        (task_id, cur, role, *scope_params, role),
    ).fetchone()
    return int(row["n"])


def commit(conn: sqlite3.Connection, role: str, task_id: str, up_to: int,
           *,
           cycle_key: str | None = None,
           slice_id: str | None = None) -> int:
    """提交 cursor（只前进不回退）；cycle 与 task-wide 各自独立。

    ``slice_id`` 存在时只推进该 Slice 的显式 cursor；绝不推进兄弟 Slice
    或 cycle cursor（#222）。所有 cursor 都落在 canonical
    ``context_inbox_cursors``（#240）。
    """
    from ..db.v18x_inbox import shadow_inbox_cursor

    effective = cycle_key
    updated_at = now_iso()
    if slice_id:
        cur = max(_slice_cursor(conn, role, slice_id), int(up_to))
        shadow_inbox_cursor(
            conn, role_slug=role, task_id=task_id, slice_id=slice_id,
            cycle_key=effective or None, last_activity_id=cur,
            updated_at=updated_at)
        conn.commit()
        return cur
    cur = max(_cursor(conn, role, task_id, cycle_key=effective), int(up_to))
    shadow_inbox_cursor(
        conn, role_slug=role, task_id=task_id,
        cycle_key=effective or None, last_activity_id=cur,
        updated_at=updated_at)
    conn.commit()
    return cur
