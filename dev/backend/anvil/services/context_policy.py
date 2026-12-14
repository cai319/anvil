"""Compatibility facade for the two pure policy modules (#398).

Expand–contract migration: callers keep importing ``context_policy`` while
they move by concept. ``context_window_policy`` owns windows, thresholds,
failure categories, Context Slots and delivery; ``context_fit_policy`` owns
the context-fit evidence, causes, decisions, flags and caps. This facade is
deleted in #402 once every caller imports its own module.
"""
from __future__ import annotations

from .context_fit_policy import *  # noqa: F401,F403
from .context_fit_policy import __all__ as _FIT_EXPORTS
from .context_window_policy import *  # noqa: F401,F403
from .context_window_policy import __all__ as _WINDOW_EXPORTS

__all__ = [*_WINDOW_EXPORTS, *_FIT_EXPORTS]
