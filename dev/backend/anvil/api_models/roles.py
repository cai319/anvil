"""Role profile, home, version and metric response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel
from ..schemas import SubagentRecordOut


class RoleHomeTreeOut(ApiModel):
    slug: str
    home_path: str | None = None
    files: list[str] = Field(default_factory=list)


class RoleHomeFileOut(ApiModel):
    slug: str
    path: str
    content: str


class RoleHomeHistoryOut(ApiModel):
    slug: str
    path: str | None = None
    commits: list[str] = Field(default_factory=list)


class RoleVersionOut(ApiModel):
    version: int
    display_name: str | None = None
    source: str | None = None
    kind: str | None = None
    status: str | None = None
    created_at: str | None = None
    content_hash: str | None = None
    note: str | None = None


class RoleVersionPageOut(ApiModel):
    items: list[RoleVersionOut] = Field(default_factory=list)
    total: int | None = None
    limit: int | None = None
    offset: int | None = None


class RoleMetricsOut(ApiModel):
    role: str
    runs: int = 0
    runs_by_status: dict[str, int] = Field(default_factory=dict)
    tasks_total: int = 0
    tasks_done: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    today_total_tokens: int = 0


class RoleToolsOut(ApiModel):
    preset: str | None = None
    max_tool_tokens: int | None = None
    allowlist: list[dict] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)
    updated_at: str | None = None


class RoleCatalogOut(ApiModel):
    skills: list[str] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)


class RoleProfileOut(ApiModel):
    system_prompt: str = ""
    responsibilities: list[str] = Field(default_factory=list)


class RoleGenerateOut(ApiModel):
    working_mode: str | None = None
    skill_description: str | None = None
    system_prompt: str | None = None
    responsibilities: list[str] | None = None


class RoleEffectiveConfigOut(ApiModel):
    role: str | None = None
    runtime: dict | None = None
    workspace: dict | None = None
    tools: dict | None = None
    projection: dict | None = None
    effective: dict | None = None


class ToolEstimateOut(ApiModel):
    estimate: int = 0


class RoleSubagentsOut(ApiModel):
    items: list[SubagentRecordOut] = Field(default_factory=list)
