"""Request-model normalization shared by use-case services."""
from __future__ import annotations

from typing import Any

from ...public_contract import LEGACY_EXECUTION_INPUTS, legacy_execution_input_hint
from .errors import ValidationFailed


def payload(body: Any) -> dict[str, Any]:
    """Return the request payload without mutating the Pydantic model.

    ``exclude_unset`` preserves legacy ``.get`` semantics: omitted fields are
    absent and explicit ``null`` values stay present.
    """
    if body is None:
        return {}
    if hasattr(body, "model_dump"):
        return dict(body.model_dump(exclude_unset=True))
    if isinstance(body, dict):
        return dict(body)
    return {}


def reject_legacy_execution_inputs(data: dict[str, Any]) -> None:
    for name in LEGACY_EXECUTION_INPUTS:
        if name in data:
            raise ValidationFailed(legacy_execution_input_hint(name))


def split_csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    items = [part.strip() for part in str(value).split(",") if part.strip()]
    return items or None
