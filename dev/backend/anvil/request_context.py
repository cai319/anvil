"""Request-scoped trace id (``request_id``) propagation (#491).

A client may send ``X-Request-Id``; otherwise the access middleware generates
one. The value is stored in a ``ContextVar`` so service-layer code (Run
creation, workflow creation, wake enqueue, ledger events) can attach the same
id without threading it through every signature. Scheduler work runs on a
separate thread, so it reloads the id from the persisted workflow/wake row and
re-establishes the scope for that unit of work.
"""
from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

_ALLOWED = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_VAR: ContextVar[str | None] = ContextVar("anvil_request_id", default=None)


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]


def sanitize_request_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or not _ALLOWED.match(text):
        return None
    return text


def get_request_id() -> str | None:
    return _VAR.get()


def set_request_id(value: str | None):
    return _VAR.set(sanitize_request_id(value) if value is not None else None)


def reset_request_id(token) -> None:
    try:
        _VAR.reset(token)
    except ValueError:  # pragma: no cover - different context
        _VAR.set(None)


@contextmanager
def request_scope(request_id: object):
    """Bind a persisted/request id for the duration of a block.

    ``None``/invalid values are a no-op so an outer scope (for example a wake
    request being flushed) is preserved.
    """
    sanitized = sanitize_request_id(request_id)
    if sanitized is None:
        yield
        return
    token = _VAR.set(sanitized)
    try:
        yield
    finally:
        reset_request_id(token)
