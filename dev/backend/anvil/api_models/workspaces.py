"""Workspace, channel and membership response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel
from ..schemas import WorkspaceKnowledgeOut


class ChannelOut(ApiModel):
    id: str
    name: str
    repo: str | None = None
    description: str | None = None
    knowledge_repo: str | None = None
    member_count: int
    participant_count: int | None = None
    task_count: int
    created_at: str
    updated_at: str | None = None


class ParticipantOut(ApiModel):
    workspace_id: str
    role_slug: str
    joined_at: str


class MemberOut(ApiModel):
    workspace_id: str
    role_slug: str
    access: str
    joined_at: str | None = None


class WorkspaceTreeOut(ApiModel):
    id: str
    root: str | None = None
    files: list = Field(default_factory=list)
    status: list = Field(default_factory=list)


class WorkspaceDiffOut(ApiModel):
    id: str
    changes: list = Field(default_factory=list)


class WorkspaceMergeOut(ApiModel):
    workspace: str
    base_branch: str | None = None
    branch: str | None = None
    merged: bool | None = None
    message: str | None = None


class WorkspaceKnowledgeReviewOut(ApiModel):
    cards: list[WorkspaceKnowledgeOut] = Field(default_factory=list)


class HarvestOut(ApiModel):
    cards: list[WorkspaceKnowledgeOut] = Field(default_factory=list)
    created: int | None = None
    skipped: int | None = None
