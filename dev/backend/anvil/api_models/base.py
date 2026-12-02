"""Shared base model for documented API responses."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ApiModel(BaseModel):
    """Base for documented response models (extra keys are allowed)."""

    model_config = ConfigDict(extra="allow")
