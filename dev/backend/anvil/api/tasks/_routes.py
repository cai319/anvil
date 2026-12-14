"""Import the task route modules in the original registration order.

Each submodule decorates the shared ``router`` from ``._core``; importing them
in this order keeps path matching and generated OpenAPI operations identical to
the pre-split single module.
"""
from __future__ import annotations

import importlib

from ._core import router  # noqa: F401 — shared router populated by imports

# Order matters: this is the pre-split declaration order.
_SEGMENTS = (
    "crud", "deliverables", "knowledge", "timeline", "lifecycle",
    "knowledge_repos", "claims", "delegations", "conversation", "decisions",
    "planning", "clarification", "dispatches", "evaluations",
)

for _name in _SEGMENTS:
    importlib.import_module(f"{__package__}.{_name}")
