"""Workflow 决策步骤的返工上限语义。

``max_rework`` 存的是允许自动打回的轮数。``UNLIMITED_REWORK``（-1）表示
不设上限：决策步骤可以一直打回并自动返工，直到人工主动调整或终止。

``ANVIL_MAX_REWORK_CEILING``（#371）提供一个可选的全局安全阀：配置为正数时
把 ``-1`` 收紧为该上限，避免自动返工循环无界放大；有限值（0/正整数）保持
原语义，``HITL_REWORK_ESCALATE_AFTER`` 与人工驳回语义不变。
"""
from . import config

UNLIMITED_REWORK = -1
REWORK_CEILING_CLAMPED_EVENT = "workflow.rework_ceiling_clamped"


def rework_ceiling() -> int:
    """Read the configured ceiling at call time (0 = disabled)."""
    return max(0, int(getattr(config, "MAX_REWORK_CEILING", 0) or 0))


def effective_rework_limit(max_rework: int) -> int:
    """Clamp unlimited rework to the configured ceiling; leave finite values."""
    ceiling = rework_ceiling()
    if int(max_rework) == UNLIMITED_REWORK and ceiling > 0:
        return ceiling
    return int(max_rework)
