"""Timeline SQL fragments shared by the timeline and mention lifecycle.

These helpers live in their own module so :mod:`anvil.services.tasks.timeline`
can import :mod:`anvil.services.mention_lifecycle` at module level (for
``waiting_for_human``) without forming an import cycle: the lifecycle imports
the scope/ordering fragments from here instead of from ``timeline``.
"""
from __future__ import annotations


def _mention_scope_sql(slice_key: str | None, step_id: str | None,
                       alias: str = "") -> tuple[list[str], list]:
    """与 ``_in_slice_scope`` / 时间线过滤一致的 mention 作用域条件。

    时间线行里 audit 的 step/slice 始终为 NULL，因此这些条件只约束 activities。
    """
    prefix = f"{alias}." if alias else ""
    cycle_expr = f"{prefix}cycle_key"
    clauses: list[str] = []
    params: list = []
    if step_id:
        clauses.append(f"({prefix}step_id IS NULL OR {prefix}step_id=?)")
        params.append(step_id)
        if slice_key:
            # 没有 step 坐标的历史事件按 cycle/slice 归属过滤。
            clauses.append(
                f"({prefix}step_id IS NOT NULL OR {cycle_expr} IS NULL "
                f"OR {cycle_expr}=?)")
            params.append(slice_key)
    elif slice_key:
        clauses.append(
            f"({cycle_expr} IS NULL OR {cycle_expr}=?)")
        params.append(slice_key)
    else:
        clauses.append(f"{cycle_expr} IS NULL")
    return clauses, params


def _activity_after_sql(alias: str = "") -> str:
    """严格位于给定 activity 之后的行（按时间线的 ``(ts, key)`` 语义）。"""
    prefix = f"{alias}." if alias else ""
    # 时间线 key 是 ``activity-<id>`` 文本；同 created_at 时按该 key 排序。
    return (f"({prefix}created_at > ? OR ({prefix}created_at = ? AND "
            f"('activity-' || {prefix}id) > ?))")
