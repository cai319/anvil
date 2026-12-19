"""Visibility guard for agent-authored timeline messages.

Agent roles sometimes use a real ``task comment``/``mention`` call as a probe
for CLI arguments, leaving placeholder rows such as "占位" in the task thread.
Human messages stay unrestricted; agent messages must carry real content.
"""
from __future__ import annotations

import re

from .errors import ValidationFailed

_PLACEHOLDER_TOKENS = frozenset({
    "占位",
    "占位符",
    "占位消息",
    "测试",
    "测试消息",
    "placeholder",
    "test",
    "ping",
    "pong",
    "tbd",
    "todo",
})
_PUNCT_AND_SPACE = re.compile(r"[\s\W_]+", re.UNICODE)


def _normalized(message: str) -> str:
    return _PUNCT_AND_SPACE.sub("", message or "").casefold()


def reject_placeholder_message(role: str | None, message: str, *,
                               channel: str = "comment") -> None:
    """Reject placeholder-only agent comments/mentions before persistence."""
    if not role or role == "human":
        return
    normalized = _normalized(message)
    if not normalized or normalized in _PLACEHOLDER_TOKENS:
        raise ValidationFailed(
            f"agent {channel} body cannot be empty or a placeholder; "
            "only post substantive progress or findings (use --help to inspect "
            "CLI arguments instead of sending test messages)")
