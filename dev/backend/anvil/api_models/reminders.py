"""Reminder response models."""
from __future__ import annotations

from .base import ApiModel


class ReminderOut(ApiModel):
    id: str
    role_slug: str
    kind: str
    cron_expr: str | None = None
    fire_at: str | None = None
    when_condition: str | None = None
    prompt: str | None = None
    status: str
    next_fire_at: str | None = None
    created_at: str
