"""Task API: routes split by resource/action, old import path preserved."""
from __future__ import annotations

from ._core import (
    _strip_leading_mention, _strip_leading_mentions, delegation_request_router,
    router,
)
from . import _routes as _routes  # noqa: F401 — registers routes on router

__all__ = ["delegation_request_router", "router"]
