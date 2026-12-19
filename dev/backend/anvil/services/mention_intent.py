"""Mention intent: the single source of truth for ``@human`` semantics.

v1.82 replaces the old ``mention_semantics`` helpers with one deep module that
answers four questions for every mention:

* What did the sender intend? (:class:`MentionIntent` ``notify`` / ``ask`` /
  ``decide`` -- an internal/read-model concept, never persisted.)
* Does this mention need a human reply? (``reply_required``)
* Should the sender's run stay parked? (``park_run`` -- deliberately separate
  from ``reply_required``; a draft-ready notice is a notification that still
  parks the run.)
* Is the ``anvil-questions`` block absent, renderable, or invalid?

Classification happens on the write path (:func:`classify`); legacy persisted
payloads are normalized on read with :func:`resolve`.  :func:`parked_sql`
mirrors ``resolve(...).park_run`` for the scheduler's SQL queries.

``clarify`` is a payload/UI context only: it never forces a reply.  Producer
contexts passed as :class:`MentionContext` are not persisted.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .slice_decisions import (
    MAX_OPTIONS,
    MAX_QUESTIONS,
    MIN_OPTIONS,
    MIN_QUESTIONS,
    QUESTION_BLOCK_RE,
    InvalidQuestions,
    validate_questions,
)
from .clarification_ledger import validate_question_lifecycle


class MentionIntent(str, Enum):
    """Sender intent (internal/read model only; never persisted)."""

    NOTIFY = "notify"
    ASK = "ask"
    DECIDE = "decide"


class QuestionBlockStatus(str, Enum):
    """Presence/validity of an ``anvil-questions`` block."""

    NONE = "none"
    RENDERABLE = "renderable"
    INVALID = "invalid"


class MentionContext(str, Enum):
    """Non-persisted producer vocabulary for system mentions.

    ``notify+park`` contexts keep the sender's run parked without making a
    todo; ``ask`` contexts need human action.
    """

    # notify + park
    DRAFT_READY = "draft_ready"
    REVIEW_REQUESTED = "review_requested"
    FINAL_REVIEW = "final_review"
    DISPATCH_COMPLETED = "dispatch_completed"
    ROLE_CREATED = "role_created"
    # ask
    DELEGATION_SUBMITTED = "delegation_submitted"
    REWORK_UNASSIGNED = "rework_unassigned"
    REPLAN_APPROVAL = "replan_approval"
    CLARIFICATION_STALE = "clarification_stale"


# Persisted / legacy system events that genuinely need a human to act.
ACTIONABLE_EVENTS = frozenset({
    "step_failed",
    "rework_exhausted",
    "run_cap_exceeded",
    "run.brief_changed",
    "clarification_stale",
    "role_suggestion_rejected",
})

# System pseudo-senders are not real roles: humans cannot reply to them, so
# their human-targeted mentions are notification-only, never reply requests.
PSEUDO_SENDERS = frozenset({"workflow", "system"})

NOTIFY_CONTEXTS = frozenset({
    MentionContext.DRAFT_READY,
    MentionContext.REVIEW_REQUESTED,
    MentionContext.FINAL_REVIEW,
    MentionContext.DISPATCH_COMPLETED,
    MentionContext.ROLE_CREATED,
})

ASK_CONTEXTS = frozenset({
    MentionContext.DELEGATION_SUBMITTED,
    MentionContext.REWORK_UNASSIGNED,
    MentionContext.REPLAN_APPROVAL,
    MentionContext.CLARIFICATION_STALE,
})

QUESTION_MARKER = "anvil-questions"


@dataclass(frozen=True)
class QuestionBlock:
    """Parsed ``anvil-questions`` block.

    ``questions_present`` tracks whether the raw block carried a non-empty
    ``questions`` list even when none survive normalization; clarify round
    counting keeps its old meaning by using this instead of renderability.
    """

    status: QuestionBlockStatus = QuestionBlockStatus.NONE
    questions: list[dict] = field(default_factory=list)
    questions_present: bool = False
    diagnostic: str | None = None


@dataclass(frozen=True)
class MentionIntentResult:
    """Fully classified mention: intent plus the two persisted flags."""

    intent: MentionIntent
    reply_required: bool
    park_run: bool
    question_block: QuestionBlock = field(default_factory=QuestionBlock)
    invalid_question: str | None = None


# ---------------------------------------------------------------------------
# Question-block parsing
# ---------------------------------------------------------------------------

def _text(value: Any) -> str:
    return str(value or "").strip()


class _LifecycleValidationError(ValueError):
    """A clarification question is missing required lifecycle metadata."""


def _normalize_question(raw: Any, *, lifecycle: bool = False,
                        allow_legacy: bool = False,
                        index: int = 1) -> dict | None:
    """Lenient per-question normalization mirroring frontend ``normalizeQuestion``.

    Drops malformed questions: no text, no options list, or fewer than two unique
    keyed options.  Surplus valid options are truncated to four, as the frontend
    does (``options.slice(0, 4)``).  ``recommend`` is optional and only kept when
    it names a surviving option key.

    With ``lifecycle=True`` (new clarification ``anvil-questions`` blocks) each
    question must declare a fixed-enum ``dimension`` (``other`` is historical
    only) and a boolean ``blocking``; violations raise a diagnostic instead of
    silently falling back to ``other``.  ``allow_legacy=True`` is for historical
    read/backfill paths: missing metadata is preserved as unclassified instead
    of marking the historical block malformed.
    """
    if not isinstance(raw, dict):
        return None
    text = _text(raw.get("text"))
    if not text or not isinstance(raw.get("options"), list):
        return None
    options: list[dict] = []
    seen: set[str] = set()
    for option in raw["options"]:
        if not isinstance(option, dict):
            continue
        key = _text(option.get("key"))
        label = _text(option.get("text"))
        if not key or not label or key in seen:
            continue
        seen.add(key)
        options.append({"key": key, "text": label})
    if len(options) < MIN_OPTIONS:
        return None
    options = options[:MAX_OPTIONS]
    recommend = _text(raw.get("recommend"))
    raw_id = raw.get("id")
    why = _text(raw.get("why")) or None
    blocking_raw = raw.get("blocking")
    if lifecycle:
        try:
            dimension, blocking = validate_question_lifecycle(
                raw, index, allow_legacy=allow_legacy)
        except ValueError as exc:
            raise _LifecycleValidationError(str(exc)) from exc
    else:
        # #352/#354：保留可选维度供覆盖度与指标统计；未知维度由 ledger 归入 other。
        dimension = _text(raw.get("dimension")) or None
        blocking = blocking_raw if isinstance(blocking_raw, bool) else None
    return {
        "id": None if raw_id is None else str(raw_id),
        "text": text,
        "dimension": dimension,
        "options": options,
        "recommend": recommend if recommend in seen else None,
        "why": why,
        "blocking": blocking,
    }


def _normalize_questions_lenient(questions: list[Any], *,
                                 lifecycle: bool = False,
                                 allow_legacy: bool = False) -> list[dict]:
    if lifecycle:
        normalized: list[dict] = []
        for index, raw in enumerate(questions, start=1):
            item = _normalize_question(
                raw, lifecycle=True, allow_legacy=allow_legacy, index=index)
            if item is not None:
                normalized.append(item)
        return normalized[:MAX_QUESTIONS]
    kept = [q for q in (_normalize_question(raw) for raw in questions) if q]
    return kept[:MAX_QUESTIONS]


def parse_question_block(message: str | None, *, strict: bool,
                         lifecycle: bool = False,
                         allow_legacy: bool = False) -> QuestionBlock:
    """Parse the ``anvil-questions`` block out of a mention message.

    No block -> ``none``.  Strict parsing (``--decision``) reuses
    :func:`slice_decisions.validate_questions`; any violation yields
    ``invalid`` plus a diagnostic.  Lenient parsing mirrors the frontend: it
    drops malformed questions, truncates each to four options and the batch to
    three questions, and is renderable when any question survives.
    ``questions_present`` is true whenever the raw block lists any question,
    even if none render.

    ``lifecycle=True`` selects the clarification question contract (#461):
    every question must carry a fixed-enum ``dimension`` and boolean
    ``blocking``; missing/invalid metadata makes the whole block invalid with a
    diagnostic so it is never booked silently.  Historical/backfill callers
    pass ``allow_legacy=True`` to preserve legacy blocks as unclassified.
    """
    match = QUESTION_BLOCK_RE.search(message or "")
    if match is None:
        return QuestionBlock()
    try:
        payload = json.loads(match.group(1).strip())
    except (TypeError, ValueError):
        return QuestionBlock(
            status=QuestionBlockStatus.INVALID,
            questions_present=False,
            diagnostic="anvil-questions block is not valid JSON",
        )
    questions = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(questions, list):
        return QuestionBlock(
            status=QuestionBlockStatus.INVALID,
            questions_present=False,
            diagnostic="anvil-questions must contain a questions list",
        )
    present = len(questions) > 0
    if strict:
        try:
            normalized = validate_questions(questions)
        except InvalidQuestions as exc:
            return QuestionBlock(
                status=QuestionBlockStatus.INVALID,
                questions_present=present,
                diagnostic=str(exc),
            )
        return QuestionBlock(
            status=QuestionBlockStatus.RENDERABLE,
            questions=normalized,
            questions_present=present,
        )
    try:
        normalized = _normalize_questions_lenient(
            questions, lifecycle=lifecycle, allow_legacy=allow_legacy)
    except _LifecycleValidationError as exc:
        return QuestionBlock(
            status=QuestionBlockStatus.INVALID,
            questions_present=present,
            diagnostic=str(exc),
        )
    if not normalized:
        return QuestionBlock(
            status=QuestionBlockStatus.INVALID,
            questions_present=present,
            diagnostic=(
                "anvil-questions has no renderable questions "
                f"(need {MIN_QUESTIONS}-{MAX_QUESTIONS} with "
                f"{MIN_OPTIONS}-{MAX_OPTIONS} unique options each)"
            ),
        )
    return QuestionBlock(
        status=QuestionBlockStatus.RENDERABLE,
        questions=normalized,
        questions_present=present,
    )


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def _value(value: Any) -> Any:
    """Compare enums and their raw string values uniformly."""
    return value.value if isinstance(value, Enum) else value


def classify(*, target: str, message: str,
             context: MentionContext | str | None = None,
             event: str | None = None, need_reply: bool = False,
             notify: bool = False, park: bool = False,
             decision: bool = False, decision_id: str | None = None,
             question_block: QuestionBlock | None = None,
             lifecycle: bool = False,
             sender: str | None = None) -> MentionIntentResult:
    """Classify an outgoing mention into intent + persisted flags.

    Precedence for a human target: decision, renderable block, invalid block,
    ``need_reply``, actionable event/context, then notification.  ``clarify``
    is deliberately not an input: it is a payload/UI context only.  A reply
    always implies parking the sender's run.

    ``notify`` is the explicit default marker (an approved spec interface): it
    keeps the result a notification, but structural reply signals -- a decision,
    a renderable/invalid block, ``need_reply``, or an actionable event/context --
    take precedence over it.  ``lifecycle=True`` applies the clarification
    question schema (#461) when parsing the message block.  System pseudo
    senders (``workflow`` / ``system``) can only send notifications.
    """
    block = (question_block if question_block is not None
             else parse_question_block(
                 message, strict=False, lifecycle=lifecycle))

    if (str(target) == "human"
            and str(sender or "").strip().lower() in PSEUDO_SENDERS):
        # Pseudo senders cannot ask for a reply, but a notify+park producer
        # context (review request, dispatch completion, ...) still parks the
        # sender's run. Actionable signals downgrade to a notice and only
        # park when the caller explicitly asked for it.
        ctx = _value(context)
        return MentionIntentResult(
            intent=MentionIntent.NOTIFY,
            reply_required=False,
            park_run=bool(park) or ctx in NOTIFY_CONTEXTS,
            question_block=block,
        )

    if target != "human":
        return MentionIntentResult(
            intent=MentionIntent.NOTIFY,
            reply_required=False,
            park_run=True,
            question_block=block,
        )

    if decision or decision_id:
        return MentionIntentResult(
            intent=MentionIntent.DECIDE,
            reply_required=True,
            park_run=True,
            question_block=block,
            invalid_question=(block.diagnostic
                              if block.status is QuestionBlockStatus.INVALID
                              else None),
        )

    if block.status is QuestionBlockStatus.RENDERABLE:
        return MentionIntentResult(
            intent=MentionIntent.ASK,
            reply_required=True,
            park_run=True,
            question_block=block,
        )

    if block.status is QuestionBlockStatus.INVALID:
        return MentionIntentResult(
            intent=MentionIntent.ASK,
            reply_required=True,
            park_run=True,
            question_block=block,
            invalid_question=block.diagnostic,
        )

    if need_reply:
        return MentionIntentResult(
            intent=MentionIntent.ASK,
            reply_required=True,
            park_run=True,
            question_block=block,
        )

    ctx = _value(context)
    if _value(event) in ACTIONABLE_EVENTS or ctx in ASK_CONTEXTS:
        return MentionIntentResult(
            intent=MentionIntent.ASK,
            reply_required=True,
            park_run=True,
            question_block=block,
        )

    # notify / park / notify-context: a notification that parks only when
    # requested.  Notify contexts imply parking so a draft-ready run does not
    # auto-recover before human approval.
    return MentionIntentResult(
        intent=MentionIntent.NOTIFY,
        reply_required=False,
        park_run=bool(park) or ctx in NOTIFY_CONTEXTS,
        question_block=block,
    )


def _legacy_brief_confirm(message: str,
                          clarification_status: str | None) -> bool:
    """Old brief-confirmation mention: actionable but structurally unmarked."""
    return (
        clarification_status == "in_progress"
        and "简报卡" in message
        and ("确认" in message or "跳过" in message)
    )


def resolve(payload: dict[str, Any] | None, message: str | None = None,
            *, clarification_status: str | None = None,
            sender: str | None = None) -> MentionIntentResult:
    """Resolve persisted/legacy mention flags on the read path.

    Explicit ``reply_required`` / ``park_run`` win.  Otherwise legacy payloads
    are inferred from structural signals (decision id, actionable event, a
    question block, a persisted ``invalid_question`` marker, or the old brief
    card + confirm/skip pattern when ``clarification_status`` is supplied).
    ``clarify`` alone never implies a reply.  Legacy payloads with no flags
    default to parking the run so an upgrade does not auto-recover old runs.
    System pseudo senders are always read as notifications even for legacy
    rows that persisted ``reply_required=true``.
    """
    data = payload if isinstance(payload, dict) else {}
    text = message if message is not None else str(data.get("message") or "")
    block = parse_question_block(text, strict=False)
    if (str(data.get("target") or "human") == "human"
            and str(sender or "").strip().lower() in PSEUDO_SENDERS):
        # Read rows remain notifications (never reply requests) but keep their
        # persisted parking flag so ``parked_sql`` and resolve() agree.
        if "park_run" in data:
            park_run = bool(data.get("park_run"))
        elif "reply_required" in data:
            park_run = bool(data.get("reply_required"))
        else:
            park_run = True
        return MentionIntentResult(
            intent=MentionIntent.NOTIFY,
            reply_required=False,
            park_run=park_run,
            question_block=block,
        )
    persisted_invalid = data.get("invalid_question")
    if block.status is QuestionBlockStatus.INVALID:
        invalid_question = block.diagnostic
    elif persisted_invalid:
        invalid_question = str(persisted_invalid)
        block = QuestionBlock(
            status=QuestionBlockStatus.INVALID,
            questions=block.questions,
            questions_present=block.questions_present,
            diagnostic=invalid_question,
        )
    else:
        invalid_question = None

    has_decision = bool(data.get("decision_id"))
    if "reply_required" in data:
        reply_required = bool(data.get("reply_required"))
    else:
        reply_required = bool(
            has_decision
            or block.status in (QuestionBlockStatus.RENDERABLE,
                                QuestionBlockStatus.INVALID)
            or persisted_invalid
            or _value(data.get("event")) in ACTIONABLE_EVENTS
            or _legacy_brief_confirm(text, clarification_status)
        )

    intent = ((MentionIntent.DECIDE if has_decision else MentionIntent.ASK)
              if reply_required else MentionIntent.NOTIFY)

    # Persisted flags win on the read path (the reply=>park invariant is a
    # write-path guarantee enforced by classify, not a repair rule for old
    # rows).
    if "park_run" in data:
        park_run = bool(data.get("park_run"))
    elif "reply_required" in data:
        park_run = bool(data.get("reply_required"))
    else:
        park_run = True

    return MentionIntentResult(
        intent=intent,
        reply_required=reply_required,
        park_run=park_run,
        question_block=block,
        invalid_question=invalid_question,
    )


def build_payload(base: dict[str, Any],
                  result: MentionIntentResult) -> dict[str, Any]:
    """Return a copy of ``base`` with only the persisted mention flags set.

    ``intent`` and ``question_block`` stay in-memory; ``invalid_question`` is
    persisted only when the result carries a diagnostic.
    """
    payload = dict(base)
    payload["reply_required"] = bool(result.reply_required)
    payload["park_run"] = bool(result.park_run)
    payload.pop("invalid_question", None)
    if result.invalid_question:
        payload["invalid_question"] = result.invalid_question
    return payload


def payload_with_intent(base: dict[str, Any], *, target: str,
                        message: str, **classify_kwargs: Any) -> dict[str, Any]:
    """Adapter for direct ``ledger.emit_activity(kind="mention")`` producers.

    Classifies the mention and returns ``base`` with the resolved flags.  The
    caller keeps its own commit boundary.
    """
    result = classify(target=target, message=message, **classify_kwargs)
    return build_payload(base, result)


def parked_sql(column: str = "payload_json") -> str:
    """SQL ``CASE`` predicate matching :func:`resolve`'s ``park_run``.

    Explicit ``park_run`` wins; otherwise an explicit ``reply_required`` is
    used; otherwise legacy rows are treated as parked (``1``).  ``json_type``
    distinguishes a missing key from an explicit JSON ``null``.
    """
    col = str(column)
    return (
        "CASE"
        f" WHEN json_type({col}, '$.park_run') IS NOT NULL"
        f" THEN json_extract({col}, '$.park_run')"
        f" WHEN json_type({col}, '$.reply_required') IS NOT NULL"
        f" THEN json_extract({col}, '$.reply_required')"
        " ELSE 1 END"
    )
