"""v1.8x #212: approved revision + Meeple binding shadow tables."""
from __future__ import annotations

from anvil.db import connect
from anvil.services import workflow as wf_service
from anvil.util import now_iso


def _conn(tmp_path):
    c = connect(str(tmp_path / "rev.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','rev','todo',?,?)", (now, now))
    c.commit()
    return c


def test_creation_writes_revision_and_pointer(tmp_path):
    conn = _conn(tmp_path)
    try:
        wf = wf_service.create_workflow(conn, "T1", {
            "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
        })
        row = conn.execute(
            "SELECT * FROM workflow_revisions WHERE workflow_id=?",
            (wf["id"],)).fetchone()
        assert row is not None
        assert row["revision_no"] == 1
        assert row["status"] == "approved"
        pointer = conn.execute(
            "SELECT approved_revision_id FROM workflows WHERE id=?",
            (wf["id"],)).fetchone()["approved_revision_id"]
        assert pointer == row["revision_id"]
        assert wf_service.get_workflow(conn, wf["id"])["id"] == wf["id"]
    finally:
        conn.close()


def test_template_mapping_is_snapshotted(tmp_path):
    conn = _conn(tmp_path)
    try:
        wf = wf_service.create_workflow(conn, "T1", {
            "template": {
                "id": "tpl-1", "version": 3,
                "role_mapping": {"meeple_dev": "developer"},
            },
            "steps": [{"id": "S1", "title": "flat", "role": "developer"}],
        })
        rev = conn.execute(
            "SELECT revision_id, template_id, template_version, "
            "meeple_role_binding_json FROM workflow_revisions "
            "WHERE workflow_id=?", (wf["id"],)).fetchone()
        assert rev["template_id"] == "tpl-1"
        assert rev["template_version"] == 3
        assert '"meeple_dev": "developer"' in rev["meeple_role_binding_json"]
        binding = conn.execute(
            "SELECT role_slug FROM workflow_revision_meeple_bindings "
            "WHERE revision_id=? AND meeple_key='meeple_dev'",
            (rev["revision_id"],)).fetchone()
        assert binding["role_slug"] == "developer"
        current = conn.execute(
            "SELECT role_slug FROM workflow_meeple_bindings "
            "WHERE workflow_id=? AND meeple_key='meeple_dev'",
            (wf["id"],)).fetchone()
        assert current["role_slug"] == "developer"
    finally:
        conn.close()
