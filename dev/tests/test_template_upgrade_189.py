"""Offline v1 template staging never edits published or original draft rows."""
import json

import pytest

from anvil.db import connect
from anvil.services import templates
from anvil.services.template_upgrade_189 import prepare_templates


@pytest.fixture
def conn(tmp_path):
    db = connect(str(tmp_path / "templates.db"))
    try:
        yield db
    finally:
        db.close()


def create(conn):
    return templates.create_template(
        conn, "not-for-logs", layout={"A": {"x": 1, "y": 2}},
        definition={
            "schema_version": 1,
            "role_slots": [{"key": "owner", "label": "sensitive"}],
            "steps": [{"id": "A", "title": "work", "role_slot": "owner",
                       "kind": "task", "depends_on": []}],
        })["id"]


@pytest.mark.parametrize("publish", [False, True])
def test_append_reversible_draft(conn, publish):
    tid = create(conn)
    if publish:
        templates.publish(conn, tid)
    original = templates.get_version(conn, tid, 1)
    before = conn.total_changes
    assert prepare_templates(conn, apply=False) == [
        {"template_id": tid, "version": 1, "status": "ready", "reasons": []}]
    assert conn.total_changes == before
    conn.execute("BEGIN")
    assert prepare_templates(conn, apply=True) == [
        {"template_id": tid, "version": 1, "draft_version": 2,
         "status": "staged", "reasons": []}]
    current = templates.get_template(conn, tid)
    assert current["published_version"] == (1 if publish else None)
    assert current["draft"]["definition"]["schema_version"] == 2
    assert current["draft"]["layout"] == original["layout"]
    assert current["draft"]["revision"] > original["revision"]
    assert templates.get_version(conn, tid, 1) == original
    staged = conn.total_changes
    assert prepare_templates(conn, apply=True)[0]["status"] == "skipped"
    assert conn.total_changes == staged
    conn.rollback()
    assert templates.get_version(conn, tid, 2) is None
    assert templates.get_version(conn, tid, 1) == original


def test_ambiguous_or_damaged_sources_never_modified(conn):
    archived, unsafe, damaged, orphan, malformed = [create(conn) for _ in range(5)]
    templates.archive_template(conn, archived)
    source = templates.get_version(conn, unsafe, 1)["definition"]
    source["steps"][0]["contract"] = {"secret": "restricted"}
    source["verification"] = [{"verifier_slot": "owner"}]
    templates.save_draft(conn, unsafe, definition=source)
    conn.execute("UPDATE workflow_template_versions SET definition_hash='broken' "
                 "WHERE template_id=?", (damaged,))
    conn.execute("UPDATE workflow_template_versions SET definition_json='bad' "
                 "WHERE template_id=?", (malformed,))
    conn.execute("UPDATE workflow_templates SET draft_version=3 WHERE id=?", (orphan,))
    before = conn.total_changes
    rows = prepare_templates(conn, apply=True)
    assert conn.total_changes == before
    assert {row["template_id"]: row["reasons"] for row in rows} == {
        archived: ["archived"], unsafe: ["contract", "verification"],
        damaged: ["hash_mismatch"], orphan: ["version_conflict"],
        malformed: ["invalid_source"],
    }
    assert {row["template_id"] for row in rows if row["status"] == "skipped"} == {archived}
    for secret in ("restricted", "sensitive", "owner", "not-for-logs"):
        assert secret not in json.dumps(rows)


def test_require_caller_owned_transaction(conn):
    create(conn)
    with pytest.raises(ValueError, match="outer transaction"):
        prepare_templates(conn, apply=True)


def test_interactive_conversion_preserves_old_draft_and_layout(conn):
    tid = create(conn)
    before = templates.get_version(conn, tid, 1)
    result = templates.migrate_template_to_v2(conn, tid, base_revision=before["revision"])
    assert result["draft_version"] == 2
    assert result["draft"]["layout"] == before["layout"]
    assert templates.get_version(conn, tid, 1) == before


def test_interactive_conversion_rejects_unrepresentable_loop(conn):
    from anvil.util import ConflictError

    tid = create(conn)
    source = templates.get_version(conn, tid, 1)["definition"]
    source["steps"][0]["loop"] = {"body": [{"id": "verify"}]}
    templates.save_draft(conn, tid, source)
    before = templates.get_version(conn, tid, 1)
    with pytest.raises(ConflictError, match="loop"):
        templates.migrate_template_to_v2(conn, tid)
    assert templates.get_template(conn, tid)["draft"] == before
