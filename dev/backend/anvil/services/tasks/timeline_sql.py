"""Timeline SQL fragments shared by the timeline and mention lifecycle.

These helpers live in their own module so :mod:`anvil.services.tasks.timeline`
can import :mod:`anvil.services.mention_lifecycle` at module level (for
``waiting_for_human``) without forming an import cycle: the lifecycle imports
the scope/ordering fragments from here instead of from ``timeline``.
"""
from __future__ import annotations


def cycle_scope_sql(slice_key: str | None, *, alias: str = "",
                    task_wide: bool = False) -> tuple[list[str], list]:
    """SQL cycle scope shared by transcript reads and mention helpers."""
    if task_wide:
        return [], []
    prefix = f"{alias}." if alias else ""
    cycle_expr = f"{prefix}cycle_key"
    if slice_key:
        return ([f"({cycle_expr} IS NULL OR {cycle_expr}=?)"], [slice_key])
    return ([f"{cycle_expr} IS NULL"], [])


def activity_scope_matches(cycle_key: str | None,
                           step_id: str | None, *,
                           slice_key: str | None = None,
                           step_id_filter: str | None = None,
                           task_wide: bool = False) -> bool:
    """Python mirror of ``_mention_scope_sql`` / ``cycle_scope_sql``."""
    if task_wide:
        return True
    if step_id_filter:
        if step_id is not None and step_id != step_id_filter:
            return False
        if slice_key:
            return not (
                step_id is None and cycle_key is not None
                and cycle_key != slice_key)
        return True
    if slice_key:
        return not (cycle_key is not None and cycle_key != slice_key)
    return cycle_key is None


def activity_after_key(anchor_ts: str, anchor_key: str,
                       activity_ts: str | None,
                       activity_key: str) -> bool:
    """Python mirror of ``_activity_after_sql`` ordering."""
    if activity_ts is None:
        return False
    if activity_ts > anchor_ts:
        return True
    if activity_ts < anchor_ts:
        return False
    return activity_key > anchor_key


def _mention_scope_sql(slice_key: str | None, step_id: str | None,
                       alias: str = "") -> tuple[list[str], list]:
    """与时间线过滤一致的 mention 作用域条件。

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
        return clauses, params
    return cycle_scope_sql(slice_key, alias=alias)


def _activity_after_sql(alias: str = "") -> str:
    """严格位于给定 activity 之后的行（按时间线的 ``(ts, key)`` 语义）。"""
    prefix = f"{alias}." if alias else ""
    # 时间线 key 是 ``activity-<id>`` 文本；同 created_at 时按该 key 排序。
    return (f"({prefix}created_at > ? OR ({prefix}created_at = ? AND "
            f"('activity-' || {prefix}id) > ?))")
