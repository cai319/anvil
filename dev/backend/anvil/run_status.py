"""Single source of run-status constants.

All run-status call sites — set declarations and inline SQL status lists — use
these categories. The legacy duplicate declarations were removed by T36 and
`tests/test_run_status_constants.py` guards against reintroducing them.

Run lifecycle (9 states): created | projecting | running | suspended |
submitted | reviewing | completed | failed | abandoned.
"""
from __future__ import annotations

from .sql_utils import sql_list, sql_placeholders
from .status_vocab import RUN_STATUSES

# 真正占用进程/额度的执行阶段。
EXECUTING_RUN_STATUSES = ("created", "projecting", "running")
# 并发额度只看真正占用执行资源的 run；created 是排队项，计入会让它自己
# 在 claim 时把自己数满，形成队列自锁。
CONCURRENCY_RUN_STATUSES = ("projecting", "running")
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
# 投影只允许从这些状态进入 projecting；投影绝不复活终态 run。
PROJECTABLE_RUN_STATUSES = ("created", "projecting", "suspended")
# 人工 restart/reset 允许的来源：活跃态 + failed（人工恢复失败 run）。
# completed/abandoned 是不可逆终态，不能被 reset 复活。
RESTARTABLE_RUN_STATUSES = ACTIVE_RUN_STATUSES + ("failed",)
# 全集：顺序与词表单一来源 `anvil.status_vocab.RUN_STATUSES` 一致。
ALL_RUN_STATUSES = RUN_STATUSES

# ``sql_list`` / ``sql_placeholders`` 由 ``anvil.sql_utils`` 统一实现，这里再导出
# 以保留 ``run_status.sql_list(...)`` 的既有调用点。
__all__ = [
    "EXECUTING_RUN_STATUSES",
    "REVIEW_RUN_STATUSES",
    "SUSPENDED_RUN_STATUSES",
    "ACTIVE_RUN_STATUSES",
    "TERMINAL_RUN_STATUSES",
    "DISPATCHABLE_RUN_STATUSES",
    "PROJECTABLE_RUN_STATUSES",
    "RESTARTABLE_RUN_STATUSES",
    "ALL_RUN_STATUSES",
    "sql_list",
    "sql_placeholders",
]
