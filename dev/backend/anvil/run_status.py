"""Single source of run-status constants.

Expand phase (T35): this module is the canonical home for the run-status
categories. Legacy declarations in `services.runs`, `services.clarification`,
`services.role_state`, `services.rsi`, `services.governance`, and
`services.tasks` are intentionally left untouched; T36 migrates call sites here
and a later contract step removes the duplicates. Until then
`tests/test_run_status_constants.py` guards that this source matches them.

Run lifecycle (9 states): created | projecting | running | suspended |
submitted | reviewing | completed | failed | abandoned.
"""
from __future__ import annotations

from typing import Iterable

# 真正占用进程/额度的执行阶段。
EXECUTING_RUN_STATUSES = ("created", "projecting", "running")
# 控制面 HITL 等待：已提交或评审中。
REVIEW_RUN_STATUSES = ("submitted", "reviewing")
# 挂起：进程可活着但空闲，不占并发额度。
SUSPENDED_RUN_STATUSES = ("suspended",)
# 活跃会话：进程可能活着（主页「实时会话」只展示这些）。
ACTIVE_RUN_STATUSES = (
    "created", "projecting", "running", "submitted", "reviewing", "suspended",
)
# 终态：进入后不得再被投递/复活（人工 reopen 走显式路径）。
TERMINAL_RUN_STATUSES = ("completed", "failed", "abandoned")
# 可被角色队列投递；submitted/reviewing 是控制面 HITL 状态，不可投递。
DISPATCHABLE_RUN_STATUSES = ("created", "projecting", "running", "suspended")
# 全集。
ALL_RUN_STATUSES = ACTIVE_RUN_STATUSES + TERMINAL_RUN_STATUSES


def sql_list(statuses: Iterable[str] = ACTIVE_RUN_STATUSES) -> str:
    """Quoted, comma-separated literals for an inline ``status IN (...)`` clause."""
    return ",".join(f"'{status}'" for status in statuses)


def sql_placeholders(statuses: Iterable[str] = ACTIVE_RUN_STATUSES) -> str:
    """Comma-separated ``?`` placeholders for a parameterized ``IN (...)`` clause."""
    return ",".join("?" for _ in statuses)
