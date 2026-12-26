"""S3 (#314): per-source derive/project parity snapshot.

The fixture under ``fixtures/human_todo_s3_parity.json`` was captured as part
of the S3 extraction commit (``2c71928f``); it is a frozen snapshot of the
pre-extraction behaviour, not a file that predates that commit. A difference
here means the fold or a projection changed observable behaviour. Timestamps
are normalized; the SLA notice todo id is random by design.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from anvil.db import connect
from anvil.services import human_todo_sources as sources
from anvil.services import human_todos as ht
from anvil.services import inbox
from human_todo_source_fixtures import _NOW, _OLD, seed_parity_fixture

_FIXTURE = Path(__file__).parent / "fixtures" / "human_todo_s3_parity.json"
_ISO_TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?\+00:00")
_SLA_ID = re.compile(r"^l4_notice:[0-9a-f-]{36}$")


def _norm(value):
    if isinstance(value, dict):
        return {key: ("<elapsed>" if key == "waiting_seconds" else _norm(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [_norm(item) for item in value]
    if isinstance(value, str):
        text = _ISO_TS.sub("<ts>", value)
        if _SLA_ID.match(text):
            return "l4_notice:<sla-todo>"
        return text
    return value


def _expected() -> dict:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _stable_item(item: dict) -> dict:
    return {
        "id": item["id"],
        "kind": item["kind"],
        "title": item["title"],
        "detail": item["detail"],
        "task_id": item["task_id"],
        "actor": item["actor"],
        "actor_kind": item["actor_kind"],
        "role_slug": item["role_slug"],
        "evidence_refs": item["evidence_refs"],
        "recommended_default": item["recommended_default"],
        "history": item["history"],
        "object_type": item["object_type"],
        "object_id": item["object_id"],
        "action": item["action"],
        "todo_kind": item["todo_kind"],
        "blocking": item["blocking"],
        "expected_action": item["expected_action"],
        "meta_keys": sorted(item["meta"].keys()),
    }


def test_derive_all_matches_the_frozen_parity_snapshot():
    conn = connect(":memory:")
    try:
        seed_parity_fixture(conn)
        rows = []
        for definition, draft in sources.derive_all(conn):
            declared = sources.validate(definition, draft.shape)
            rows.append({
                "source": definition.id,
                "key": [declared.object_type, str(draft.object_id),
                        declared.action],
                "kind": declared.kind,
                "blocking": declared.blocking,
                "title": draft.title,
                "task_id": draft.task_id,
                "expected_action": draft.expected_action,
                "provenance": f"human_todo_sync:{definition.id}",
                "context": draft.context,
                "evidence_refs": list(draft.evidence_refs),
            })
    finally:
        conn.close()
    # ``derive_all`` yields in catalogue order; compare the same sorted
    # projection, and pin the catalogue iteration order separately below.
    rows.sort(key=lambda row: (row["source"], *row["key"]))

    assert _norm(rows) == _norm(_expected()["derived"])


def test_derive_all_yields_sources_in_catalogue_order():
    conn = connect(":memory:")
    try:
        seed_parity_fixture(conn)
        seen: list[str] = []
        for definition, _draft in sources.derive_all(conn):
            if not seen or seen[-1] != definition.id:
                seen.append(definition.id)
    finally:
        conn.close()

    catalogue_order = [
        definition.id for definition in sources.sources()
        if definition.derive is not None and definition.id != "finding"]
    assert seen == catalogue_order


def test_sync_and_inbox_match_the_frozen_parity_snapshot():
    conn = connect(":memory:")
    try:
        seed_parity_fixture(conn)
        ht.sync(conn, now=_NOW)
        items = [_stable_item(item) for item in inbox.collect(conn)["items"]]
    finally:
        conn.close()
    items.sort(key=lambda item: (item["kind"], item["id"]))

    # v1.89 adds explicit action capabilities to the original blocker.
    # Keep the historic snapshot intact and compare all other keys exactly.
    expected = _expected()["inbox"]
    for item in expected:
        if item["kind"] == "blocker":
            item["meta_keys"] = sorted([*item["meta_keys"], "can_dismiss", "recovery_options"])
    assert _norm(items) == _norm(expected)


def test_project_selects_the_registered_source_by_column():
    conn = connect(":memory:")
    try:
        delegation = ht.upsert(
            conn, "task", "D1", "review", "l1_gate", source="delegation",
            title="delegated")
        review = ht.upsert(
            conn, "task", "T1", "review", "l1_gate", source="task_review",
            title="final")
    finally:
        conn.close()

    delegated = sources.project(conn, delegation)
    final = sources.project(conn, review)
    assert (delegated.item_id, delegated.inbox_kind) == (
        "delegation:D1", "delegation")
    assert (final.item_id, final.inbox_kind) == ("review:T1", "review")


def test_project_falls_back_for_unknown_sources_without_crashing():
    conn = connect(":memory:")
    try:
        conn.execute(
            "INSERT INTO human_todos (id, object_type, object_id, action, kind, "
            "state, blocking, title, context, expected_action, "
            "evidence_refs_json, provenance, created_at, updated_at) "
            "VALUES ('legacy-1','task','T-LEGACY','review','l1_gate','open',1,"
            "'legacy','{}','do it','[]','',?,?)", (_OLD, _OLD))
        conn.commit()
        todo = ht.get(conn, "legacy-1")
        projection = sources.project(conn, todo)
    finally:
        conn.close()

    assert projection.item_id == "l1_gate:legacy-1"
    assert projection.inbox_kind == "l1_gate"
    assert projection.title == "legacy"


def test_quality_review_inbox_follows_owner_action_reopen_and_removal():
    """Sync may expire a missing review, but never resolves an active request."""
    from anvil.services import quality_reviews

    conn = connect(":memory:")
    try:
        seed_parity_fixture(conn)
        key = ("quality_review", "Q1", "handle")

        def cards():
            ht.sync(conn)
            return [item for item in inbox.collect(conn)["items"]
                    if item["kind"] == "quality_review"]

        card, = cards()
        assert card["id"] == "quality_review:Q1"
        assert card["meta"]["review_id"] == "Q1"
        assert card["meta"]["status"] == "pending"
        assert card["blocking"] is False
        assert (card["actor"], card["actor_kind"]) == ("human", "human")
        assert [item["todo_id"] for item in cards()] == [card["todo_id"]]
        resolved = quality_reviews.act(
            conn, "T-QUALITY", "Q1", "human", "respond", 1, "确认使用本月实际交付")
        assert cards() == []
        assert ht.get(conn, key).state.value == "resolved"
        quality_reviews.act(
            conn, "T-QUALITY", "Q1", "human", "reopen", resolved["version"], "修订统计范围")
        reopened, = cards()
        assert reopened["id"] == card["id"]
        assert reopened["todo_id"] == card["todo_id"]
        conn.execute("DELETE FROM quality_reviews WHERE id='Q1'")
        assert cards() == []
        assert ht.get(conn, key).state.value == "expired"
    finally:
        conn.close()
