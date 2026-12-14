"""Operator kill-switch response models (#343)."""
from __future__ import annotations

from .base import ApiModel


class OperationSwitchOut(ApiModel):
    operation: str
    stopped: bool
    changed: bool | None = None
    reason: str | None = None
    actor: str | None = None


class OperationsStatusOut(ApiModel):
    cycles: dict
    publishing: dict


class WorkflowOperationOut(ApiModel):
    operation: str
    workflow_id: str
    task_id: str | None = None
    paused_runs: list[str] | None = None
    terminated: bool | None = None
    status: str | None = None


class RollbackOperationOut(ApiModel):
    operation: str
    role: str | None = None
    version: int | None = None
    previous_version: int | None = None
    manifest_digest: str | None = None
    created: bool | None = None
    published_at: str | None = None
    published_by: str | None = None
