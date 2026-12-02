"""Run read/reset response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel
from ..schemas import RunOut


class RunSandboxOut(ApiModel):
    run_id: str | None = None
    instance_id: str | None = None
    instance: dict | None = None
    backend: str | None = None
    profile: str | None = None
    network: str | None = None
    capabilities: dict = Field(default_factory=dict)
    peak: dict = Field(default_factory=dict)
    exit_reason: str | None = None


class RunTimelineEventOut(ApiModel):
    key: str
    ts: str | None = None
    kind: str | None = None
    role: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    payload: dict = Field(default_factory=dict)


class RunLogOut(ApiModel):
    run_id: str
    exists: bool
    content: str = ""
    log_path: str | None = None
    truncated: bool | None = None


class RunResetOut(RunOut):
    reset: str
    backup: str | None = None
