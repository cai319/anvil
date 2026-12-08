"""Inbox and action-card response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class InboxItemOut(ApiModel):
    id: str
    kind: str
    title: str | None = None
    detail: str | None = None
    task_id: str | None = None
    task_title: str | None = None
    role_slug: str | None = None
    actor: str | None = None
    actor_kind: str | None = None
    created_at: str | None = None


class InboxOut(ApiModel):
    count: int = 0
    notice_count: int = 0
    items: list[InboxItemOut] = Field(default_factory=list)


class InboxAckOut(ApiModel):
    ok: bool = True
    item_id: str


class AgentInboxOut(ApiModel):
    task_id: str | None = None
    cycle_key: str | None = None
    cursor: int | str | None = None
    unread: int | None = None
    items: list[dict] = Field(default_factory=list)


class AgentInboxCommitOut(ApiModel):
    task_id: str | None = None
    cycle_key: str | None = None
    cursor: int | str | None = None


class ActionCardOut(ApiModel):
    id: str
    task_id: str | None = None
    role_slug: str | None = None
    kind: str | None = None
    status: str | None = None
    payload: dict | None = None
    reason: str | None = None
    decision_note: str | None = None
    created_at: str | None = None
    decided_at: str | None = None
