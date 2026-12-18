"""Compatibility shim: access policy lives in ``anvil.services.access_control``.

Keep the historical import path ``anvil.api.access`` working; all functions
are re-exported explicitly (the import lint forbids star imports).
"""
from __future__ import annotations

from ..services.access_control import (
    assert_role_read,
    assert_role_self,
    assert_run_read,
    assert_task_bound,
    assert_task_read,
    assert_workspace_read,
    assert_workspace_write,
    can_task_read,
    can_workspace_read,
    enforce_task_permission,
    is_agent,
    task_read_filter,
)

__all__ = [
    "assert_role_read",
    "assert_role_self",
    "assert_run_read",
    "assert_task_bound",
    "assert_task_read",
    "assert_workspace_read",
    "assert_workspace_write",
    "can_task_read",
    "can_workspace_read",
    "enforce_task_permission",
    "is_agent",
    "task_read_filter",
]
