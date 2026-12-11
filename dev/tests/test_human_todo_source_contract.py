"""S1 (#312): the HumanTodo source catalogue is the single source descriptor.

The expected values below are pinned from the pre-change ``human_todos``
vocabulary and the actual producer ``source`` strings. They are written out in
full (not recomputed from the catalogue) so a vocabulary or ownership drift has
to be a deliberate, reviewed change.
"""
from __future__ import annotations

import pytest

from anvil import status_vocab
from anvil.db import connect
from anvil.services import human_todo_sources as sources
from anvil.services import human_todos as ht

# ---------------------------------------------------------------------------
# Pinned contract: every pre-change (kind, object_type, action) combination.
# ---------------------------------------------------------------------------

EXPECTED_VOCABULARY: frozenset[tuple[str, str, str]] = frozenset({
    ("l1_gate", "workflow_step", "review"),
    ("l1_gate", "workflow_step", "approve_acceptance"),
    ("l1_gate", "workflow_step", "rework_escalation"),
    ("l1_gate", "decision_request", "answer"),
    ("l1_gate", "finding", "confirm"),
    ("l1_gate", "finding", "mark_false_positive"),
    ("l1_gate", "finding", "request_changes"),
    ("l1_gate", "finding_board", "confirm_board"),
    ("l1_gate", "board_draft", "approve"),
    ("l1_gate", "task", "review"),
    ("l1_gate", "task", "rework_escalation"),
    ("l1_gate", "clarification", "confirm_brief"),
    ("l1_gate", "clarification", "skip_brief"),
    ("l1_gate", "lesson", "approve"),
    ("l1_gate", "proposal", "approve"),
    ("l1_gate", "action_card", "approve"),
    ("l1_gate", "sandbox_job", "approve"),
    ("l1_gate", "rsi_candidate", "approve"),
    ("l1_gate", "runtime_proposal", "transition"),
    ("l2_request", "mention", "reply"),
    ("l2_request", "blocker", "escalate"),
    ("l3_ops", "blocker", "escalate"),
    ("l4_notice", "mention", "acknowledge_notice"),
    ("l4_notice", "task", "acknowledge_notice"),
    ("l3_ops", "run", "repair"),
    ("l3_ops", "workflow", "repair"),
    ("l3_ops", "task", "repair"),
    ("l3_ops", "mention_delivery", "repair"),
})

# Swept sources are materialized by ``human_todos.sync``; producers upsert
# their own todo. Inventory taken from the actual ``source`` strings.
EXPECTED_SOURCE_OWNERSHIP: dict[str, str] = {
    "slice_decision": "swept",
    "decision": "swept",
    "acceptance": "swept",
    "gate": "swept",
    "finding": "swept",
    "finding_board": "swept",
    "board_draft": "swept",
    "delegation": "swept",
    "task_review": "swept",
    "clarification": "swept",
    "lesson": "swept",
    "proposal": "swept",
    "action": "swept",
    "poc_job": "swept",
    "rsi_candidate": "swept",
    "runtime_proposal": "swept",
    "mention_reply": "swept",
    "notice": "swept",
    "blocker_escalation": "producer",
    "rework_escalation": "producer",
    "mention_delivery": "producer",
    "child_handoff": "producer",
    "reconcile_self_heal": "producer",
    "closeout_repair": "producer",
    "sla_overdue": "producer",
}

# Legacy inbox ``kind`` per source (the adapter's display partition).
EXPECTED_INBOX_KINDS: dict[str, str] = {
    "slice_decision": "slice_decision",
    "decision": "decision",
    "acceptance": "decision",
    "gate": "gate",
    "finding": "finding",
    "finding_board": "finding",
    "board_draft": "draft",
    "delegation": "delegation",
    "task_review": "review",
    "clarification": "clarification",
    "lesson": "lesson",
    "proposal": "proposal",
    "action": "action",
    "poc_job": "poc_job",
    "rsi_candidate": "rsi_candidate",
    "runtime_proposal": "runtime_proposal",
    "mention_reply": "mention",
    "notice": "notification",
    "rework_escalation": "gate",
    "sla_overdue": "notification",
}

_ACTIONABLE_KINDS = frozenset({"l1_gate", "l2_request", "l4_notice"})

# Sources that intentionally live only on the governance surface (L3) and
# therefore never project into the inbox. The guard test below fails when a
# registered source is neither fixtured nor listed here, so a new L3-only
# source cannot slip in unannounced.
L3_ONLY_SOURCES: frozenset[str] = frozenset({
    "mention_delivery",
    "child_handoff",
    "reconcile_self_heal",
    "closeout_repair",
})

_ALL_SOURCES = sources.sources()
_ALL_SOURCE_IDS = [definition.id for definition in _ALL_SOURCES]


def _actionable_shapes(definition: sources.SourceDef) -> list[sources.TodoShape]:
    return [shape for shape in definition.shapes
            if shape.kind in _ACTIONABLE_KINDS]


_SWEPT_SOURCES = [definition for definition in _ALL_SOURCES
                  if definition.ownership == sources.SWEPT]
_ACTIONABLE_SHAPE_CASES = [
    pytest.param(definition, shape,
                 id=f"{definition.id}-{shape.kind}-{shape.object_type}-"
                    f"{shape.action}")
    for definition in _ALL_SOURCES
    for shape in _actionable_shapes(definition)
]


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def parity_conn():
    """The frozen S3 fixture, re-seeded per test.

    Function scope is deliberate: the autouse feature-flag reset restores
    ``ACCEPTANCE_STEP_ENABLED`` to its environment default after every test, so
    the fixture must run after that reset to keep the acceptance source live.
    """
    from tests.test_human_todo_source_parity import _seed_parity_fixture

    connection = connect(":memory:")
    try:
        _seed_parity_fixture(connection)
        yield connection
    finally:
        connection.close()


def _shape_fixture(definition: sources.SourceDef,
                   shape: sources.TodoShape, conn) -> ht.HumanTodo:
    """An open todo carrying ``shape`` so the source's projection can run."""
    return ht.upsert(
        conn, shape.object_type, f"fixture-{definition.id}-{shape.action}",
        shape.action, shape.kind, source=definition.id,
        title=f"{definition.id} fixture",
        expected_action="处理 fixture",
        context={"detail": f"{definition.id} fixture detail"})


def test_catalogue_registers_every_source_once_with_legal_ownership():
    defined = list(sources.sources())
    ids = [definition.id for definition in defined]

    assert len(ids) == len(set(ids))
    assert set(ids) == set(EXPECTED_SOURCE_OWNERSHIP)
    for definition in defined:
        assert definition.ownership in sources.OWNERSHIPS
        assert definition.ownership == EXPECTED_SOURCE_OWNERSHIP[definition.id]
        assert definition.shapes, f"{definition.id} declares no shape"


def test_get_returns_the_registered_source_or_none():
    for source_id in EXPECTED_SOURCE_OWNERSHIP:
        definition = sources.get(source_id)
        assert definition is not None
        assert definition.id == source_id

    assert sources.get("no_such_source") is None


def test_vocabulary_is_derived_from_the_declared_shapes():
    declared = frozenset(
        shape.key
        for definition in sources.sources()
        for shape in definition.shapes)

    assert sources.VOCABULARY == declared


def test_vocabulary_is_identical_to_the_pre_change_set():
    assert sources.VOCABULARY == EXPECTED_VOCABULARY


@pytest.mark.parametrize("definition", _ALL_SOURCES, ids=_ALL_SOURCE_IDS)
def test_each_source_declares_no_duplicate_shape(definition):
    keys = [shape.key for shape in definition.shapes]
    assert len(keys) == len(set(keys)), (
        f"{definition.id} declares a duplicate shape")


def test_source_and_shape_pairs_are_unique_across_the_catalogue():
    pairs = [(definition.id, shape.key)
             for definition in _ALL_SOURCES
             for shape in definition.shapes]
    assert len(pairs) == len(set(pairs))


def test_actionable_shapes_declare_an_inbox_kind():
    """L1/L2/L4 project into the inbox; L3 stays governance-only."""
    for definition in sources.sources():
        for shape in definition.shapes:
            if shape.kind in _ACTIONABLE_KINDS:
                assert shape.inbox_kind, (
                    f"{definition.id} {shape.key} is actionable but has no "
                    "inbox_kind")
            else:
                assert shape.inbox_kind is None, (
                    f"{definition.id} {shape.key} is L3 and must not project")
    for source_id, kind in EXPECTED_INBOX_KINDS.items():
        actionable = [shape for shape in sources.get(source_id).shapes
                      if shape.kind in _ACTIONABLE_KINDS]
        assert actionable
        assert {shape.inbox_kind for shape in actionable} == {kind}


def test_pending_port_is_empty_and_every_source_body_is_registered():
    """S3 completes the port: no source may rely on the S1 exemption."""
    assert sources.PENDING_PORT == frozenset()
    for definition in sources.sources():
        actionable = [shape for shape in definition.shapes
                      if shape.kind in _ACTIONABLE_KINDS]
        if definition.ownership == sources.SWEPT:
            assert definition.derive is not None, (
                f"swept source {definition.id} must declare derive")
        for shape in actionable:
            assert shape.inbox_kind, f"{definition.id} {shape.key} needs inbox_kind"
            assert definition.project is not None, (
                f"actionable source {definition.id} must declare project")
        if not actionable:
            # Producer-owned L3 sources live on the governance surface only.
            assert definition.project is None, (
                f"L3-only source {definition.id} must stay project-less")


def test_validate_accepts_a_declared_shape_and_returns_the_declaration():
    gate = sources.get("gate")

    assert sources.validate("gate", gate.shapes[0]) is gate.shapes[0]
    # Matching is on the (kind, object_type, action) key: a shape built from
    # just the key resolves to the declared shape (with its inbox_kind).
    declared = sources.validate(
        "gate", sources.TodoShape("l1_gate", "workflow_step", "review"))
    assert declared is gate.shapes[0]
    assert sources.validate(gate, gate.shapes[0]) is gate.shapes[0]


def test_validate_rejects_an_unknown_source_or_foreign_shape():
    foreign = sources.TodoShape("l1_gate", "task", "review")
    with pytest.raises(ValueError, match="source"):
        sources.validate("no_such_source", foreign)
    with pytest.raises(ValueError, match="shape"):
        sources.validate("gate", foreign)

    # ``(l1_gate, task, review)`` is valid vocabulary but belongs to another
    # source, so a source-scoped lookup must still reject it.
    assert foreign.key in sources.VOCABULARY


def test_dataclasses_pin_the_ticket_signatures():
    shape = sources.TodoShape("l1_gate", "task", "review", True, "review")
    assert (shape.kind, shape.object_type, shape.action,
            shape.blocking, shape.inbox_kind) == (
                "l1_gate", "task", "review", True, "review")
    assert shape.key == ("l1_gate", "task", "review")

    draft = sources.TodoDraft(shape, "T1", "title", "T1", {"a": 1}, (), None)
    assert (draft.shape, draft.object_id, draft.title, draft.task_id,
            draft.context, draft.evidence_refs, draft.due_at) == (
                shape, "T1", "title", "T1", {"a": 1}, (), None)

    projection = sources.InboxProjection(
        "review:T1", "review", "title", "detail", (), None, (), "human", {})
    assert (projection.item_id, projection.inbox_kind, projection.title,
            projection.detail, projection.evidence,
            projection.recommended_default, projection.history,
            projection.actor, projection.meta_extra) == (
                "review:T1", "review", "title", "detail", (), None, (),
                "human", {})

    definition = sources.SourceDef(
        "gate", "swept", (shape,), None, None, None, None, None)
    assert (definition.id, definition.ownership, definition.shapes,
            definition.derive, definition.project, definition.close,
            definition.terminal, definition.successor) == (
                "gate", "swept", (shape,), None, None, None, None, None)


def test_source_definitions_are_frozen():
    with pytest.raises(Exception):
        sources.get("gate").id = "other"


def test_human_todos_reads_the_catalogue_vocabulary():
    """``validate_combination`` must not keep a second vocabulary copy."""
    from anvil.services import human_todos

    assert human_todos.VOCABULARY is sources.VOCABULARY

    for kind, object_type, action in EXPECTED_VOCABULARY:
        assert human_todos.validate_combination(
            kind, object_type, action).value == kind
    with pytest.raises(ValueError, match="vocabulary"):
        human_todos.validate_combination("l1_gate", "task", "approve")


# ---------------------------------------------------------------------------
# Per-source invariants (#316)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("definition", _ALL_SOURCES, ids=_ALL_SOURCE_IDS)
def test_ownership_determines_whether_the_source_derives(definition):
    """swept => derive non-null; producer => derive null."""
    if definition.ownership == sources.SWEPT:
        assert definition.derive is not None, (
            f"swept source {definition.id} must declare derive")
    else:
        assert definition.ownership == sources.PRODUCER
        assert definition.derive is None, (
            f"producer source {definition.id} must not declare derive")


@pytest.mark.parametrize("definition", _SWEPT_SOURCES,
                         ids=[d.id for d in _SWEPT_SOURCES])
def test_derive_only_yields_shapes_the_source_declares(definition, parity_conn):
    declared = {shape.key for shape in definition.shapes}
    drafts = list(definition.derive(parity_conn))
    assert drafts, f"parity fixture produced no draft for {definition.id}"
    for draft in drafts:
        assert draft.shape.key in declared, (
            f"{definition.id} derived undeclared shape {draft.shape.key}")


@pytest.mark.parametrize("definition,shape", _ACTIONABLE_SHAPE_CASES)
def test_actionable_shape_projects_into_a_generated_inbox_kind(
        definition, shape, conn):
    inbox_kinds = frozenset(status_vocab.INBOX_KINDS)
    assert shape.inbox_kind in inbox_kinds, (
        f"{definition.id} {shape.key} declares inbox_kind "
        f"{shape.inbox_kind!r}, which is not in the generated InboxKind set")
    assert definition.project is not None, (
        f"actionable source {definition.id} must declare project")

    projection = definition.project(
        conn, _shape_fixture(definition, shape, conn))

    assert projection.inbox_kind == shape.inbox_kind
    assert projection.inbox_kind in inbox_kinds
    assert projection.item_id, f"{definition.id} projected an empty item_id"
    assert projection.title, f"{definition.id} projected an empty title"
    assert projection.detail, f"{definition.id} projected an empty detail"


@pytest.mark.parametrize("definition", _ALL_SOURCES, ids=_ALL_SOURCE_IDS)
def test_inbox_reachable_source_must_declare_project(definition):
    """Nothing may reach the inbox through a projection-less source.

    L1/L2/L4 shapes are read into the inbox; L3 shapes never are. A project
    body is therefore required exactly when the source declares an actionable
    shape, and a project body is meaningless without one.
    """
    if _actionable_shapes(definition):
        assert definition.project is not None, (
            f"source {definition.id} has actionable shapes but no project")
    else:
        assert definition.project is None, (
            f"source {definition.id} has no actionable shape but declares "
            "project")


@pytest.mark.parametrize("definition", _ALL_SOURCES, ids=_ALL_SOURCE_IDS)
def test_every_source_is_fixtured_or_explicitly_l3_only(definition):
    """A new source must be covered by a fixture or marked L3-only.

    Actionable sources are exercised through ``_ACTIONABLE_SHAPE_CASES`` and the
    frozen parity fixture; L3-only producers have no inbox surface and must be
    listed in ``L3_ONLY_SOURCES`` so they cannot be forgotten silently.
    """
    if _actionable_shapes(definition):
        assert definition.id not in L3_ONLY_SOURCES, (
            f"{definition.id} is actionable and must not be marked L3-only")
    else:
        assert definition.id in L3_ONLY_SOURCES, (
            f"source {definition.id} is neither actionable nor listed in "
            "L3_ONLY_SOURCES")
        assert definition.project is None
        assert definition.derive is None


def test_l3_only_sources_and_actionable_sources_partition_the_catalogue():
    actionable = {definition.id for definition in _ALL_SOURCES
                  if _actionable_shapes(definition)}
    assert actionable | L3_ONLY_SOURCES == set(_ALL_SOURCE_IDS)
    assert actionable.isdisjoint(L3_ONLY_SOURCES)
