"""Finding-board response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class FindingExternalResultOut(ApiModel):
    submitted: list[dict] = Field(default_factory=list)
    failed: list[dict] = Field(default_factory=list)
    skipped: list[dict] = Field(default_factory=list)
    count: int | None = None
