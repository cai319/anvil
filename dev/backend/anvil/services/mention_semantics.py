"""Human mention semantics: notification vs reply-required.

v1.82: an ``@human`` mention is a notification by default.  A sender must
explicitly ask for a human reply (CLI ``--need-reply`` / API
``need_reply=true``) or create a structured decision (``--decision`` or an
``anvil-questions`` block).  Clarification questions are reply-required too.

``park_run`` is deliberately separate from ``reply_required``: a planner run
that created a draft is still parked waiting for approval, but the notice
itself does not need a human reply and should not become a todo.
"""
from __future__ import annotations

from typing import Any

# System events that genuinely need a human to act.  These keep the old
# reply-required behaviour even when the sender forgot to set the flag.
ACTIONABLE_EVENTS = frozenset({
    "step_failed",
    "rework_exhausted",
    "run_cap_exceeded",
    "run.brief_changed",
    "clarification_stale",
    "role_suggestion_rejected",
})

QUESTION_MARKER = "anvil-questions"


def requires_reply(payload: dict[str, Any] | None,
                   message: str | None = None) -> bool:
    """Whether this human mention asks the human for a reply/decision.

    New payloads carry an explicit ``reply_required`` flag.  Legacy payloads
    are inferred from structural signals: a decision id, a clarification
    question batch, an ``anvil-questions`` block, or an actionable system
    event.  Everything else is a notification (the new default).
    """
    if not payload:
        return False
    if "reply_required" in payload:
        return bool(payload.get("reply_required"))
    if payload.get("decision_id") or payload.get("clarify"):
        return True
    if str(payload.get("event") or "") in ACTIONABLE_EVENTS:
        return True
    text = message if message is not None else str(payload.get("message") or "")
    return QUESTION_MARKER in text


def parks_run(payload: dict[str, Any] | None) -> bool:
    """Whether the sender's run should stay parked waiting for this mention.

    New payloads decide explicitly.  Legacy payloads keep the historical
    behaviour (any last @human parks the run) so an upgrade does not start
    auto-recovering old planner runs.
    """
    if not payload:
        return True
    if "park_run" in payload:
        return bool(payload.get("park_run"))
    if "reply_required" in payload:
        return bool(payload.get("reply_required"))
    return True


def is_notification(payload: dict[str, Any] | None,
                    message: str | None = None) -> bool:
    return not requires_reply(payload, message)
