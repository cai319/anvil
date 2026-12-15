"""Shared low-layer decision metadata rules for DefinitionContract.

DefinitionContract (services layer) owns the decision metadata contract, while
the v2 definition shape validator (core layer) must enforce the same authority
rule without importing upward. This module is the tiny shared primitive both
layers use; DefinitionContract re-exports it as part of its public contract.
"""
from __future__ import annotations

from typing import Any

from .util import ConflictError

DECISION_AUTHORITY_VALUES = ("", "ai", "human", "joint")


def validate_authority_shape(authority: Any, *, where: str) -> None:
    """Legacy v2 shape guard: exact historical error message for bad authority."""
    normalized = (
        authority.strip().lower() if isinstance(authority, str) else None)
    if authority is not None and normalized not in DECISION_AUTHORITY_VALUES:
        raise ConflictError(
            f"{where}.decision_authority must be one of ai|human|joint, got "
            f"{authority!r}")
