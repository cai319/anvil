"""S3 (#314): per-source derive/project parity against the pre-extraction code.

The fixture under ``fixtures/human_todo_s3_parity.json`` was frozen from the
implementation *before* the extraction, so a difference here means the fold or
a projection changed observable behaviour. Timestamps are normalized; the SLA
notice todo id is random by design.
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
    # ``_derive_todos`` sorts by source/object key; ``derive_all`` yields in
    # catalogue order. Compare the same sorted projection, and pin the
    # catalogue iteration order separately below.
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

    catalogue_order = [definition.id for definition in sources.sources()
                       if definition.derive is not None]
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

    assert _norm(items) == _norm(_expected()["inbox"])


def test_shadow_reports_zero_differences_for_the_parity_fixture(monkeypatch):
    from anvil import config

    conn = connect(":memory:")
    try:
        seed_parity_fixture(conn)
        ht.sync(conn, now=_NOW)
        monkeypatch.setattr(config, "HUMAN_TODO_SHADOW", True)
        report = ht.reconcile_shadow(conn)
    finally:
        conn.close()

    assert report["enabled"] is True
    assert report["differences"]["missing_in_todos"]["count"] == 0
    assert report["differences"]["missing_in_inbox"]["count"] == 0
    assert report["counts"]["unmapped"] == 0
    assert report["derived_count"] == report["inbox_count"] == report["match_count"]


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
