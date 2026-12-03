"""Loop external dependencies survive expansion (S1 -> consumer loop)."""
from __future__ import annotations

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services.workflow_definition.loop import _expand_loop_node


def _expand(tmp_path, blocked_by):
    conn = connect(str(tmp_path / "loop.db"))
    try:
        for slug in ("sec-tester", "vuln-verifier"):
            roles_service.create(conn, slug=slug, display_name=slug, definition={})
        step = {
            "id": "S2", "title": "consumer",
            "loop": {
                "cycles": [
                    {"key": "c1", "title": "c1", "blocked_by": blocked_by},
                    {"key": "c2", "title": "c2", "blocked_by": blocked_by},
                ],
                "body": [
                    {"id": "audit", "title": "audit", "role": "sec-tester"},
                    {"id": "reproduce", "title": "reproduce",
                     "role": "vuln-verifier", "depends_on": ["audit"]},
                ],
            },
        }
        return _expand_loop_node(
            conn, step, loop_id="S2", parent_slice_id=None,
            external_deps=["S1"], depth=1, task_id=None)
    finally:
        conn.close()


def test_empty_blocked_by_keeps_external_dependency(tmp_path):
    rows = _expand(tmp_path, [])
    audit = [r for r in rows if r.get("body_step_id") == "audit"]
    assert len(audit) == 2
    for row in audit:
        assert "S1" in row["depends_on"], row


def test_serial_default_keeps_external_dependency(tmp_path):
    rows = _expand(tmp_path, None)
    audit = [r for r in rows if r.get("body_step_id") == "audit"]
    for row in audit:
        assert "S1" in row["depends_on"], row
