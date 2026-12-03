"""Runtime definition and capability response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class DefaultRuntimeOut(ApiModel):
    id: str | None = None
    runtime: dict | None = None


class RuntimeDefinitionOut(ApiModel):
    id: str
    yaml: str
    source: str | None = None
    builtin: bool = False


class RuntimeHealthOut(ApiModel):
    id: str
    ok: bool | None = None
    status: str | None = None
    detail: str | None = None
    log: str | None = None


class RuntimeCapabilitiesOut(ApiModel):
    id: str
    capabilities: dict = Field(default_factory=dict)


class RuntimeCatalogOut(ApiModel):
    runtime: str
    skills: list[dict] = Field(default_factory=list)
    mcp_servers: list[dict] = Field(default_factory=list)
