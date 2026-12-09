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
    meta: dict | None = None
    todo_id: str | None = None
    todo_kind: str | None = None
    object_type: str | None = None
    object_id: str | None = None
    action: str | None = None
    blocking: bool | None = None
    due_at: str | None = None
    expected_action: str | None = None
    evidence_refs: list[dict] = Field(default_factory=list)
    recommended_default: str | None = None
    history: list[dict] = Field(default_factory=list)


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


class HumanTodoOut(ApiModel):
    """One human-action todo, keyed by (object_type, object_id, action)."""

    id: str
    object_type: str
    object_id: str
    action: str
    kind: str
    state: str
    blocking: bool = False
    title: str = ""
    context: dict | None = None
    expected_action: str = ""
    evidence_refs: list[dict] = Field(default_factory=list)
    provenance: str = ""
    task_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    due_at: str | None = None
    resolved_at: str | None = None
    resolved_by: str | None = None
    superseded_by: str | None = None


class HumanTodosOut(ApiModel):
    count: int = 0
    items: list[HumanTodoOut] = Field(default_factory=list)


class HumanTodoAckOut(ApiModel):
    ok: bool = True
    id: str
    state: str
