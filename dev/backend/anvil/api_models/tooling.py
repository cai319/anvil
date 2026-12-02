"""Skill, MCP and tool-preset response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class SkillOut(ApiModel):
    id: str
    name: str
    description: str | None = None
    content: str | None = None
    runtime: str | None = None
    created_at: str | None = None
    updated_at: str


class SkillVersionOut(ApiModel):
    version: int
    created_at: str | None = None
    chars: int | None = None


class SkillCompatOut(ApiModel):
    skill: str | None = None
    runtime: str | None = None
    compatible: str | list[str] | None = None


class McpServerOut(ApiModel):
    id: str
    name: str
    transport: str | None = None
    command: str | None = None
    args: list | None = None
    env: dict = Field(default_factory=dict)
    url: str | None = None
    description: str | None = None
    runtime: str | None = None
    enabled: bool | None = None
    tools: list | None = None
    created_at: str | None = None
    updated_at: str | None = None


class McpTestOut(ApiModel):
    ok: bool | None = None
    server: str | None = None
    tools: list | None = None
    message: str | None = None
    elapsed_ms: int | None = None


class McpToolsOut(ApiModel):
    server: str
    tools: list[dict] = Field(default_factory=list)


class ToolImportOut(ApiModel):
    imported: list | None = None
    updated: list | None = None
    skipped: list | None = None
    count: int | None = None
    runtime: str | None = None


class ToolPresetOut(ApiModel):
    presets: dict | list | None = None


class IssueTrackerSettingsOut(ApiModel):
    server_url: str = ""
    configured: bool = False
    source_prefix: str
    field_max_chars: int


class IssueTrackerTestOut(ApiModel):
    ok: bool = False
    endpoint: str | None = None
    status: int | None = None
    latency_ms: int | None = None
    elapsed_ms: int | None = None
    error_type: str | None = None
    message: str | None = None
    body: dict | None = None
