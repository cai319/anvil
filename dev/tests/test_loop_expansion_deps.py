"""Loop external dependencies survive expansion (S1 -> consumer loop)."""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services.workflow_definition.loop import _expand_loop_node
from anvil.util import ConflictError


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


def _expand_body(tmp_path, body):
    conn = connect(str(tmp_path / "loop-meta.db"))
    try:
        for slug in ("sec-tester", "vuln-verifier"):
            roles_service.create(conn, slug=slug, display_name=slug, definition={})
        step = {
            "id": "S2", "title": "consumer",
            "loop": {
                "cycles": [{"key": "c1", "title": "c1"}],
                "body": body,
            },
        }
        return _expand_loop_node(
            conn, step, loop_id="S2", parent_slice_id=None,
            external_deps=[], depth=1, task_id=None)
    finally:
        conn.close()


def test_expand_loop_node_copies_decision_metadata(tmp_path):
    rows = _expand_body(tmp_path, [
        {"id": "audit", "role": "sec-tester", "scope_paths": ["src/"],
         "subagent_hint": True},
        {"id": "verdict", "role": "vuln-verifier", "kind": "decision",
         "depends_on": ["audit"], "on_reject": ["audit"],
         "decision_authority": "joint", "risk_level": "high",
         "reversible": False, "escalate": ["security_signoff"],
         "decision_question": "是否放行？",
         "decision_options": [{"decision": "approve", "label": "通过"}],
         "scope_paths": ["src/auth.py"], "subagent_hint": True},
    ])
    verdict = next(r for r in rows if r.get("body_step_id") == "verdict")
    assert verdict["decision_authority"] == "joint"
    assert verdict["risk_level"] == "high"
    assert verdict["reversible"] is False
    assert verdict["escalate"] == ["security_signoff"]
    assert verdict["decision_question"] == "是否放行？"
    assert verdict["decision_options"] == [
        {"decision": "approve", "label": "通过"}]
    assert verdict["scope_paths"] == ["src/auth.py"]
    assert verdict["subagent_hint"] == 1


def test_expand_loop_node_rejects_invalid_metadata_and_gate(tmp_path):
    with pytest.raises(ConflictError, match="risk_level"):
        _expand_body(tmp_path, [
            {"id": "audit", "role": "sec-tester", "risk_level": "extreme"},
        ])
    with pytest.raises(ConflictError, match="gate"):
        _expand_body(tmp_path, [
            {"id": "audit", "role": "sec-tester", "gate": True},
        ])
