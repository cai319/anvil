"""S1 (#312): the HumanTodo source catalogue is the single source descriptor.

The expected values below are pinned from the pre-change ``human_todos``
vocabulary and the actual producer ``source`` strings. They are written out in
full (not recomputed from the catalogue) so a vocabulary or ownership drift has
to be a deliberate, reviewed change.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from anvil.db import connect
from anvil.services import human_todo_sources as sources
from anvil.services import human_todos as ht
from anvil.services.human_todos import HumanTodoState
from anvil.status_vocab import InboxKind
from human_todo_source_fixtures import seed_parity_fixture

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
    ("l1_gate", "lesson_consolidation", "review"),
    ("l1_gate", "proposal", "approve"),
    ("l1_gate", "action_card", "approve"),
    ("l1_gate", "sandbox_job", "approve"),
    ("l1_gate", "rsi_candidate", "approve"),
    ("l1_gate", "runtime_proposal", "transition"),
    ("l2_request", "mention", "reply"),
    ("l2_request", "blocker", "escalate"),
    ("l2_request", "workflow_step", "escalate"),
    ("l3_ops", "blocker", "escalate"),
    ("l4_notice", "mention", "acknowledge_notice"),
    ("l4_notice", "task", "acknowledge_notice"),
    ("l3_ops", "run", "repair"),
    ("l3_ops", "run", "raise_budget"),
    ("l3_ops", "slice", "raise_budget"),
    ("l3_ops", "logical_step", "raise_budget"),
    ("l3_ops", "workflow", "repair"),
    ("l3_ops", "task", "repair"),
    ("l3_ops", "mention_delivery", "repair"),
    ("l3_ops", "workflow_step", "escalate"),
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
    "lesson_consolidation": "producer",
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
    "run_budget": "producer",
    "step_failure": "producer",
    "step_wake_budget": "producer",
    "context_fit_r4": "producer",
    "sla_overdue": "producer",
}

# Legacy inbox ``kind`` per source (the adapter's display partition).
EXPECTED_INBOX_KINDS: dict[str, str] = {
    "slice_decision": "slice_decision",
    "decision": "decision",
    "acceptance": "decision",
    "gate": "gate",
    "finding": "finding",
    "finding_board": "finding_board",
    "board_draft": "draft",
    "delegation": "delegation",
    "task_review": "review",
    "clarification": "clarification",
    "lesson": "lesson",
    "lesson_consolidation": "lesson",
    "proposal": "proposal",
    "action": "action",
    "poc_job": "poc_job",
    "rsi_candidate": "rsi_candidate",
    "runtime_proposal": "runtime_proposal",
    "mention_reply": "mention",
    "notice": "notification",
    "rework_escalation": "gate",
    "context_fit_r4": "blocker",
    "step_failure": "blocker",
    "sla_overdue": "notification",
}

_ACTIONABLE_KINDS = frozenset({"l1_gate", "l2_request", "l4_notice"})
_INBOX_KIND_VALUES = frozenset(kind.value for kind in InboxKind)

_FIXTURE = Path(__file__).parent / "fixtures" / "human_todo_s3_parity.json"

# Sources that only ever write the governance surface (L3). They have no
# derive (business actions upsert their rows) and no project (they never reach
# the inbox). Listing them is the explicit opt-out from the fixture-coverage
# guard below, so a new source cannot silently skip both.
L3_ONLY_SOURCES: frozenset[str] = frozenset({
    "mention_delivery",
    "child_handoff",
    "reconcile_self_heal",
    "closeout_repair",
    "run_budget",
    "step_wake_budget",
})

# v1.87.7 retires per-finding cards; the legacy source remains declared for
# validation/projection/terminal cleanup but emits no derived drafts.
LEGACY_EMPTY_DERIVE_SOURCES: frozenset[str] = frozenset({"finding"})


def _per_source_snapshot() -> dict:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))["per_source"]


def _ids(definition) -> str:
    return definition.id


@pytest.fixture
def parity_conn():
    """The S3 parity fixture.

    Function-scoped because ``conftest`` resets feature flags (including
    ``ACCEPTANCE_STEP_ENABLED``) before every test and the seed turns them on.
    """
    conn = connect(":memory:")
    seed_parity_fixture(conn)
    try:
        yield conn
    finally:
        conn.close()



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


def test_each_source_declares_no_duplicate_shape():
    for definition in sources.sources():
        keys = [shape.key for shape in definition.shapes]
        assert len(keys) == len(set(keys)), (
            f"{definition.id} declares a duplicate shape")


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


def test_every_source_body_is_registered():
    """S3 completes the port: no source may rely on the S1 exemption."""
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


def test_layer_zero_source_ids_match_the_catalogue():
    """S1 (#314 review): the db layer's snapshot must not drift from the catalogue.

    ``anvil.source_ids`` is a layer-0 mirror used by migrations (which may not
    import services). The catalogue stays authoritative; this test keeps the
    mirror honest.
    """
    from anvil import source_ids

    assert source_ids.SOURCE_IDS == frozenset(
        definition.id for definition in sources.sources())

    expected_unique: dict[tuple[str, str, str], str] = {}
    for definition in sources.sources():
        for shape in definition.shapes:
            if shape.key in expected_unique:
                expected_unique[shape.key] = None  # type: ignore[assignment]
            else:
                expected_unique[shape.key] = definition.id
    expected_unique = {
        key: source_id for key, source_id in expected_unique.items()
        if source_id is not None}
    assert source_ids.UNIQUE_SHAPE_SOURCES == expected_unique
    assert set(source_ids.PROVENANCE_ALIASES.values()) <= source_ids.SOURCE_IDS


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
# Per-source invariants: every source is described consistently.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("definition", sources.sources(), ids=_ids)
def test_derive_matches_ownership_and_only_emits_declared_shapes(
        definition, parity_conn):
    """swept => derive; producer => no derive; drafts stay inside the source."""
    if definition.ownership == sources.PRODUCER:
        assert definition.derive is None, (
            f"producer-owned source {definition.id} must not be swept")
        return

    assert definition.ownership == sources.SWEPT
    assert definition.derive is not None, (
        f"swept source {definition.id} must declare derive")
    allowed = {shape.key for shape in definition.shapes}
    drafts = list(definition.derive(parity_conn))
    if definition.id not in LEGACY_EMPTY_DERIVE_SOURCES:
        assert drafts, (
            f"swept source {definition.id} produced no draft on the fixture; "
            "extend the fixture so every swept source is exercised")
    else:
        # v1.87.7: per-finding inbox cards are retired; the legacy source keeps
        # its vocabulary/projection/terminal seams but derives nothing.
        assert drafts == []
    for draft in drafts:
        assert draft.shape.key in allowed, (
            f"{definition.id} derived {draft.shape.key}, which it does not "
            "declare")
        declared = sources.validate(definition, draft.shape)
        assert declared.key == draft.shape.key


@pytest.mark.parametrize("definition", sources.sources(), ids=_ids)
def test_actionable_shapes_project_a_complete_inbox_item(definition):
    """Every L1/L2/L4 shape projects; an inbox-bound source needs a projector."""
    actionable = [shape for shape in definition.shapes
                  if shape.kind in _ACTIONABLE_KINDS]
    if not actionable:
        assert definition.project is None, (
            f"L3-only source {definition.id} must stay project-less")
        return

    assert definition.project is not None, (
        f"source {definition.id} can reach the inbox but declares no project")
    for shape in actionable:
        assert shape.inbox_kind, (
            f"{definition.id} {shape.key} is actionable without inbox_kind")
        assert shape.inbox_kind in _INBOX_KIND_VALUES, (
            f"{definition.id} {shape.key} projects inbox_kind "
            f"{shape.inbox_kind!r}, which is not in the generated InboxKind set")

    conn = connect(":memory:")
    try:
        for shape in actionable:
            todo = ht.upsert(
                conn, shape.object_type, f"contract:{definition.id}",
                shape.action, shape.kind, source=definition.id,
                title=f"contract title {definition.id}",
                expected_action="contract action")
            projection = sources.project(conn, todo)
            assert projection.item_id, (
                f"{definition.id} {shape.key} projects an empty item_id")
            assert projection.title, (
                f"{definition.id} {shape.key} projects an empty title")
            assert projection.detail, (
                f"{definition.id} {shape.key} projects an empty detail")
            assert projection.inbox_kind == shape.inbox_kind
    finally:
        conn.close()


def test_per_source_derive_keys_match_the_frozen_snapshot(parity_conn):
    expected = _per_source_snapshot()
    actual: dict[str, set[tuple[str, str, str]]] = {
        definition.id: set() for definition in sources.sources()}
    for definition, draft in sources.derive_all(parity_conn):
        declared = sources.validate(definition, draft.shape)
        actual[definition.id].add(
            (declared.object_type, str(draft.object_id), declared.action))

    for source_id, entry in expected.items():
        frozen = [tuple(key) for key in entry["derive_keys"]]
        assert sorted(actual[source_id]) == sorted(frozen), (
            f"derived keys for {source_id} drifted from the frozen S3 snapshot")

    # The snapshot must describe every source that derives or projects, and
    # nothing else.
    covered = {definition.id for definition in sources.sources()
               if definition.derive is not None
               or definition.project is not None}
    assert set(expected) == covered


def test_per_source_legacy_item_id_prefixes_match_the_frozen_snapshot():
    """The legacy inbox id prefix is part of the frozen S3 contract."""
    expected = _per_source_snapshot()
    conn = connect(":memory:")
    try:
        seed_parity_fixture(conn)
        ht.sync(conn)
        seen: dict[str, set[str]] = {}
        for todo in ht.list_open(conn):
            source_id = todo.source
            projection = sources.project(conn, todo)
            seen.setdefault(source_id, set()).add(
                projection.item_id.split(":", 1)[0])
    finally:
        conn.close()

    for source_id, entry in expected.items():
        assert sorted(seen.get(source_id, set())) == entry["item_id_prefixes"], (
            f"legacy item-id prefixes for {source_id} drifted from the frozen "
            "S3 snapshot")


def test_every_source_is_fixture_covered_or_explicitly_l3_only():
    """No source may be registered without a fixture or a deliberate L3 opt-out."""
    covered = set(_per_source_snapshot())
    assert covered.isdisjoint(L3_ONLY_SOURCES), (
        "a source cannot be both fixture-covered and L3-only")

    registered = {definition.id for definition in sources.sources()}
    assert registered == covered | L3_ONLY_SOURCES, (
        "register a fixture for the missing source(s) or mark them L3-only")

    for definition in sources.sources():
        if definition.id not in L3_ONLY_SOURCES:
            continue
        assert definition.derive is None and definition.project is None, (
            f"L3-only source {definition.id} must not derive or project")
        assert all(shape.kind == "l3_ops" for shape in definition.shapes), (
            f"L3-only source {definition.id} declares an inbox shape")


def test_sources_declaring_close_resolve_on_close():
    """Per-source harness; the descriptor ``close`` callback is exercised
    synthetically today.

    The public close surface is ``human_todo_sources.close(conn, source_id,
    *, object_id, action, by, note)`` (spec #311). No production source needs a
    close *side effect* yet, so the callback itself is covered by the synthetic
    ``SourceDef`` in ``test_human_todo_close_contract.py`` and the real paths
    are covered by the business-action tests. This harness activates per source
    as soon as a descriptor declares ``close``; no no-op hooks are registered
    just to satisfy it.
    """
    declared = [definition for definition in sources.sources()
                if definition.close is not None]
    if not declared:
        pytest.skip(
            "no production source needs a close side effect; callback seam "
            "covered synthetically in test_human_todo_close_contract.py")

    close = getattr(sources, "close", None)
    assert close is not None, (
        "a descriptor declares close but human_todo_sources.close() is missing")

    for definition in declared:
        shape = next(
            (candidate for candidate in definition.shapes
             if candidate.kind in _ACTIONABLE_KINDS),
            definition.shapes[0])
        object_id = f"close:{definition.id}"
        conn = connect(":memory:")
        try:
            todo = ht.upsert(
                conn, shape.object_type, object_id, shape.action, shape.kind,
                source=definition.id, title=f"close {definition.id}",
                expected_action="close me")
            assert ht.get(conn, todo.id).state is HumanTodoState.OPEN
            close(conn, definition.id, object_id=object_id,
                  action=shape.action, by="human", note="contract")
            assert ht.get(conn, todo.id).state is HumanTodoState.RESOLVED, (
                f"source {definition.id} did not resolve its todo on close")
        finally:
            conn.close()
