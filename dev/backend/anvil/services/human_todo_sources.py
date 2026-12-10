"""HITL source catalogue: each HumanTodo source is described exactly once.

``SourceDef`` is the single descriptor for a producer category. ``sync``,
the inbox adapter and the vocabulary all read it; a source is never described
independently in three backend files again (spec #311).

Vocabulary note: kinds are plain strings here so this module stays
dependency-free. The values match ``human_todos.HumanTodoKind`` exactly; the
contract test pins the union against the pre-change vocabulary.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

# Ownership: the todo is materialized by ``human_todos.sync`` (swept) or
# written by the source's own business action (producer).
SWEPT = "swept"
PRODUCER = "producer"
OWNERSHIPS: frozenset[str] = frozenset({SWEPT, PRODUCER})


@dataclass(frozen=True)
class TodoShape:
    """One ``(kind, object_type, action)`` a source is allowed to produce."""

    kind: str
    object_type: str
    action: str
    blocking: bool = True
    inbox_kind: str | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.object_type, self.action)


@dataclass(frozen=True)
class TodoDraft:
    """What a source's ``derive(conn)`` yields for one object."""

    shape: TodoShape
    object_id: str
    title: str = ""
    task_id: str | None = None
    context: Any = None
    evidence_refs: tuple[dict, ...] = ()
    due_at: str | None = None


@dataclass(frozen=True)
class InboxProjection:
    """The source-specific half of an inbox item; the adapter adds the rest."""

    item_id: str
    inbox_kind: str
    title: str = ""
    detail: str = ""
    evidence: tuple[dict, ...] = ()
    recommended_default: Any = None
    history: tuple[dict, ...] = ()
    actor: str | None = None
    meta_extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SourceDef:
    """The only description of one HumanTodo source."""

    id: str
    ownership: str
    shapes: tuple[TodoShape, ...]
    derive: Callable[..., Any] | None = None
    project: Callable[..., Any] | None = None
    close: Callable[..., Any] | None = None
    terminal: Callable[..., Any] | None = None
    successor: Any = None


# --- catalogue --------------------------------------------------------------

# Entries are declared in a stable order (swept sources first, then producers);
# ``derive_all`` will iterate this order so materialization is deterministic.
SOURCE_CATALOGUE: tuple[SourceDef, ...] = (
    SourceDef(
        id="slice_decision",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "decision_request", "answer",
                          True, "slice_decision"),),
    ),
    SourceDef(
        id="decision",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "workflow_step", "review",
                          True, "decision"),),
    ),
    SourceDef(
        id="acceptance",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "workflow_step", "approve_acceptance",
                          True, "decision"),),
    ),
    SourceDef(
        id="gate",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "workflow_step", "review",
                          True, "gate"),),
    ),
    SourceDef(
        id="finding",
        ownership=SWEPT,
        shapes=(
            TodoShape("l1_gate", "finding", "confirm", True, "finding"),
            TodoShape("l1_gate", "finding", "mark_false_positive",
                      True, "finding"),
            TodoShape("l1_gate", "finding", "request_changes",
                      True, "finding"),
        ),
    ),
    SourceDef(
        id="finding_board",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "finding_board", "confirm_board",
                          True, "finding"),),
    ),
    SourceDef(
        id="board_draft",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "board_draft", "approve",
                          True, "draft"),),
    ),
    SourceDef(
        id="delegation",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "task", "review", True, "delegation"),),
    ),
    SourceDef(
        id="task_review",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "task", "review", True, "review"),),
    ),
    SourceDef(
        id="clarification",
        ownership=SWEPT,
        shapes=(
            TodoShape("l1_gate", "clarification", "confirm_brief",
                      True, "clarification"),
            TodoShape("l1_gate", "clarification", "skip_brief",
                      True, "clarification"),
        ),
    ),
    SourceDef(
        id="lesson",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "lesson", "approve", True, "lesson"),),
    ),
    SourceDef(
        id="proposal",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "proposal", "approve",
                          True, "proposal"),),
    ),
    SourceDef(
        id="action",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "action_card", "approve",
                          True, "action"),),
    ),
    SourceDef(
        id="poc_job",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "sandbox_job", "approve",
                          True, "poc_job"),),
    ),
    SourceDef(
        id="rsi_candidate",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "rsi_candidate", "approve",
                          False, "rsi_candidate"),),
    ),
    SourceDef(
        id="runtime_proposal",
        ownership=SWEPT,
        shapes=(TodoShape("l1_gate", "runtime_proposal", "transition",
                          False, "runtime_proposal"),),
    ),
    SourceDef(
        id="mention_reply",
        ownership=SWEPT,
        shapes=(TodoShape("l2_request", "mention", "reply",
                          True, "mention"),),
    ),
    SourceDef(
        id="notice",
        ownership=SWEPT,
        shapes=(TodoShape("l4_notice", "mention", "acknowledge_notice",
                          False, "notification"),),
    ),
    SourceDef(
        id="blocker_escalation",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l2_request", "blocker", "escalate", True, "blocker"),
            TodoShape("l3_ops", "blocker", "escalate", False, None),
        ),
    ),
    SourceDef(
        id="rework_escalation",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l1_gate", "workflow_step", "rework_escalation",
                      True, "gate"),
            TodoShape("l1_gate", "task", "rework_escalation", True, "gate"),
        ),
    ),
    SourceDef(
        id="mention_delivery",
        ownership=PRODUCER,
        shapes=(TodoShape("l3_ops", "mention_delivery", "repair",
                          False, None),),
    ),
    SourceDef(
        id="child_handoff",
        ownership=PRODUCER,
        shapes=(TodoShape("l3_ops", "task", "repair", False, None),),
    ),
    SourceDef(
        id="reconcile_self_heal",
        ownership=PRODUCER,
        shapes=(
            TodoShape("l3_ops", "run", "repair", False, None),
            TodoShape("l3_ops", "workflow", "repair", False, None),
            TodoShape("l3_ops", "task", "repair", False, None),
        ),
    ),
    SourceDef(
        id="closeout_repair",
        ownership=PRODUCER,
        shapes=(TodoShape("l3_ops", "task", "repair", False, None),),
    ),
    SourceDef(
        id="sla_overdue",
        ownership=PRODUCER,
        shapes=(TodoShape("l4_notice", "task", "acknowledge_notice",
                          False, "notification"),),
    ),
)

_BY_ID: dict[str, SourceDef] = {entry.id: entry for entry in SOURCE_CATALOGUE}

# The controlled vocabulary is the union of every declared shape. It must stay
# exactly equal to the pre-catalogue ``human_todos.VOCABULARY``.
VOCABULARY: frozenset[tuple[str, str, str]] = frozenset(
    shape.key
    for entry in SOURCE_CATALOGUE
    for shape in entry.shapes)

# S1 migration ledger: sources whose ``derive`` / ``project`` bodies are not
# ported yet. The tests pin the set; S3 must empty it. New sources may not
# enter this set.
PENDING_PORT: frozenset[str] = frozenset(
    entry.id for entry in SOURCE_CATALOGUE)

_ACTIONABLE_KINDS: frozenset[str] = frozenset({"l1_gate", "l2_request",
                                               "l4_notice"})


def _check_invariants(entries: tuple[SourceDef, ...] = SOURCE_CATALOGUE,
                      pending: frozenset[str] = PENDING_PORT) -> None:
    """Fail import when a source is under-described.

    Pending sources are exempt from the missing-body clauses (S1); every other
    rule still applies so a malformed shape can never reach the catalogue.
    """
    seen_ids: set[str] = set()
    for entry in entries:
        if entry.id in seen_ids:
            raise ValueError(f"duplicate human todo source id {entry.id!r}")
        seen_ids.add(entry.id)
        if entry.ownership not in OWNERSHIPS:
            raise ValueError(
                f"source {entry.id!r} has invalid ownership "
                f"{entry.ownership!r}; expected one of {sorted(OWNERSHIPS)}")
        if not entry.shapes:
            raise ValueError(f"source {entry.id!r} declares no shape")
        seen_shapes: set[tuple[str, str, str]] = set()
        for shape in entry.shapes:
            if shape.key in seen_shapes:
                raise ValueError(
                    f"source {entry.id!r} declares duplicate shape "
                    f"{shape.key}")
            seen_shapes.add(shape.key)
            if shape.kind in _ACTIONABLE_KINDS:
                if not shape.inbox_kind:
                    raise ValueError(
                        f"source {entry.id!r} shape {shape.key} is actionable "
                        "and must declare inbox_kind")
                if entry.project is None and entry.id not in pending:
                    raise ValueError(
                        f"source {entry.id!r} shape {shape.key} is actionable "
                        "and must declare project")
            elif shape.inbox_kind is not None:
                raise ValueError(
                    f"source {entry.id!r} shape {shape.key} is L3 and must "
                    "not declare inbox_kind")
        if (entry.ownership == SWEPT and entry.derive is None
                and entry.id not in pending):
            raise ValueError(
                f"swept source {entry.id!r} must declare derive")


_check_invariants()


def sources() -> tuple[SourceDef, ...]:
    """Every registered source, in deterministic declaration order."""
    return SOURCE_CATALOGUE


def get(source_id: str) -> SourceDef | None:
    """The definition for ``source_id``, or ``None`` when unregistered."""
    return _BY_ID.get(str(source_id))


def validate(source: str | SourceDef, shape: TodoShape) -> TodoShape:
    """Return the declared shape matching ``(kind, object_type, action)``.

    ``shape`` is matched by key, so a caller may pass just the triple and get
    the declaration (with its ``blocking`` / ``inbox_kind``) back. Raises
    ``ValueError`` when the source is unknown or does not declare the shape.
    """
    definition = get(source) if isinstance(source, str) else source
    if definition is None:
        raise ValueError(f"unknown human todo source {source!r}")
    key = shape.key
    for declared in definition.shapes:
        if declared.key == key:
            return declared
    allowed = sorted(declared.key for declared in definition.shapes)
    raise ValueError(
        f"human todo shape {key} is not declared by source "
        f"{definition.id!r}; declared shapes: {allowed}")
