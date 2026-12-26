"""Board decomposition and draft response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class BoardTemplateOut(ApiModel):
    name: str
    steps: list[str]


class BoardDraftOut(ApiModel):
    draft_revision: str | None = None
    id: str
    workspace_id: str | None = None
    goal: str | None = None
    tree: dict | None = None
    tree_json: str | None = None
    status: str | None = None
    kind: str | None = None
    created_by: str | None = None
    source_task: str | None = None
    created_at: str | None = None
    decided_at: str | None = None
    role_suggestion_blockers: list | None = None


class BoardParticipantsOut(ApiModel):
    roles: list[str] = Field(default_factory=list)
    participants: list[str] = Field(default_factory=list)
    add: list[str]
    missing: list[str]
    invalid: list[str] = Field(default_factory=list)
    uncovered: list[str] = Field(default_factory=list)


class BoardApproveOut(ApiModel):
    landed: list = Field(default_factory=list)
    replans: list = Field(default_factory=list)
    warnings: list = Field(default_factory=list)
    participants_added: list | None = None
    role_suggestions: dict | None = None


class BoardRejectOut(ApiModel):
    draft: BoardDraftOut | None = None
    replan: dict | None = None
    blocked: dict | list | None = None
