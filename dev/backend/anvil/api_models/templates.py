"""Workflow template and validation response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel
from ..schemas import WorkflowOut
from .board import BoardTemplateOut


class TemplateIssueOut(ApiModel):
    severity: str
    code: str | None = None
    message: str
    step_id: str | None = None
    role: str | None = None


class TemplateVersionOut(ApiModel):
    version: int
    state: str | None = None
    revision: int | None = None
    created_at: str | None = None
    published_at: str | None = None
    definition: dict | None = None
    layout: dict | None = None
    validation: list[TemplateIssueOut] | None = None
    change_note: str | None = None


class WorkflowTemplateOut(ApiModel):
    id: str
    name: str
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    use_mode: str | None = None
    status: str | None = None
    source_kind: str | None = None
    source_ref: dict | None = None
    draft_version: int | None = None
    published_version: int | None = None
    created_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    has_draft: bool | None = None
    has_published: bool | None = None
    usage_count: int | None = None
    active_workflow_count: int | None = None
    active_seed_count: int | None = None
    draft: TemplateVersionOut | None = None
    published: TemplateVersionOut | None = None
    versions: list[TemplateVersionOut] = Field(default_factory=list)


class TemplateImportSourcesOut(ApiModel):
    workflows: list[dict] = Field(default_factory=list)
    drafts: list[dict] = Field(default_factory=list)
    sops: list[BoardTemplateOut] = Field(default_factory=list)


class TemplateValidateOut(ApiModel):
    issues: list[TemplateIssueOut] = Field(default_factory=list)


class TemplateApplyPreviewOut(ApiModel):
    template: dict | None = None
    task: dict | None = None
    issues: list[TemplateIssueOut] = Field(default_factory=list)
    definition: dict | None = None
    meeple_role_binding: dict[str, str] = Field(default_factory=dict)
    task_roles: list[str] = Field(default_factory=list)
    uncovered_assignees: list[str] = Field(default_factory=list)
    conflicts: dict | None = None


class TemplateApplyOut(ApiModel):
    workflow: WorkflowOut | None = None
    applied: bool | None = None
    template_id: str | None = None
    version: int | None = None
    task_id: str | None = None
    participants_added: list | None = None
    uncovered_assignees: list | None = None
