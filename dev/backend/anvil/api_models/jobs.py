"""Background job response models (#453)."""
from __future__ import annotations

from typing import Any

from .base import ApiModel


class BackgroundJobOut(ApiModel):
    id: str
    job_id: str | None = None
    kind: str
    status: str
    idempotency_key: str | None = None
    payload: dict | None = None
    result: Any | None = None
    error: str | None = None
    attempts: int = 0
    max_attempts: int = 1
    timeout_seconds: float | None = None
    owner_role: str | None = None
    owner_task_id: str | None = None
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str | None = None
    fence: int = 0
    heartbeat_at: str | None = None
    lease_expires_at: str | None = None
    next_available_at: str | None = None
    retryable: bool | None = None
    reused: bool | None = None
    status_url: str | None = None
