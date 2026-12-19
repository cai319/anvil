"""v1.81 #281: board draft brief-version stamping and approval comparison.

The server stamps the task's *current confirmed* brief version when a
workflow/workflow_revision draft is created; agent-supplied values are ignored.
Approval rejects a stamped draft when the live brief version no longer matches.
Legacy NULL drafts and templates keep today's behaviour.
"""
from __future__ import annotations

import json

import pytest

from anvil import db
from anvil.db import connect
from anvil.services import board, roles
from anvil.util import ConflictError, now_iso

from tests.conftest import seed_task_row as _task


def _set_brief(conn, version: int, *, acceptance=("登录可用",), tid: str = "T1") -> None:
    """Persist a confirmed brief at ``version`` (mirrors what confirm/edit writes)."""
    brief = {
        "goal": "g",
        "true_intent": "t",
        "acceptance": list(acceptance),
        "non_goals": [],
        "weight": "standard",
        "plan_shape": "auto",
    }
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_version=?, "
        "intent_brief_json=? WHERE id=?",
        (version, json.dumps(brief, ensure_ascii=False), tid))
    conn.commit()


def _tree(value: str = "登录可用") -> dict:
    # #472: agent main-planning drafts use the Template/Meeple chain.
    return {
        "schema_version": 2,
        "meeple_slots": [
            {"meeple_key": "meeple_impl", "label": "实现者"},
            {"meeple_key": "meeple_verify", "label": "验证者"},
            {"meeple_key": "meeple_decide", "label": "决策者"},
        ],
        "meeple_role_binding": {
            "meeple_impl": "dev",
            "meeple_verify": "qa",
            "meeple_decide": "lead",
        },
        "steps": [
            {"step_id": "S1", "kind": "flat", "title": "实现登录",
             "meeple_slot": "meeple_impl", "verifier_meeple": "meeple_verify",
             "acceptance": ["实现登录"]},
            {"step_id": "D1", "kind": "decision", "title": "最终裁决",
             "meeple_slot": "meeple_decide", "verifier_meeple": "meeple_verify",
             "depends_on": ["S1"], "on_reject": ["S1"],
             "decision_authority": "human", "brief_refs": ["1"]},
        ],
    }


def test_agent_concrete_draft_is_rejected_for_confirmed_brief(conn):
    _set_brief(conn, 1)
    with pytest.raises(ConflictError, match="Template/Meeple"):
        _draft(conn, {"steps": [
            {"id": "S1", "title": "实现登录", "role": "dev"}]})


def _draft(conn, tree=None, *, tid: str = "T1", created_by: str = "agent:cindy"):
    return board.create_draft(
        conn, goal="g", tree=tree or _tree(), created_by=created_by,
        source_task=tid, kind="workflow")


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "draft-brief-version.db"))
    for slug in ("dev", "lead", "qa"):
        roles.create(c, slug=slug, display_name=slug, definition={})
    _task(c)
    yield c
    c.close()


# ---- migration ------------------------------------------------------------


def test_draft_brief_version_is_an_additive_nullable_migration(tmp_path):
    path = str(tmp_path / "migrate.db")
    db.connect(path).close()

    # Simulate a pre-v1.81 database: drop the additive column and its marker.
    raw = db.open_conn(path)
    try:
        raw.execute("ALTER TABLE board_drafts DROP COLUMN brief_version")
        raw.execute("DELETE FROM settings WHERE key='schema.draft_brief_version_v1'")
        raw.commit()
    finally:
        raw.close()

    conn = db.connect(path)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(board_drafts)")}
        assert "brief_version" in cols
        marker = conn.execute(
            "SELECT value FROM settings WHERE key='schema.draft_brief_version_v1'"
        ).fetchone()
        assert marker is not None and marker["value"] == "1"
        # SCHEMA_VERSION is intentionally unchanged.
        assert db.schema_version(conn) == 5
    finally:
        conn.close()

    # A second startup is idempotent.
    db.connect(path).close()


# ---- creation stamping ----------------------------------------------------


def test_workflow_draft_stamps_current_confirmed_brief_version(conn):
    _set_brief(conn, 2)
    draft = _draft(conn)
    assert draft["brief_version"] == 2


def test_agent_supplied_version_is_ignored(conn):
    _set_brief(conn, 2)
    tree = {**_tree(), "brief_version": 99}
    draft = _draft(conn, tree)
    assert draft["brief_version"] == 2


def test_draft_without_confirmed_brief_keeps_null_version(conn):
    _task(conn, "T2")
    draft = _draft(conn, {"steps": [
        {"id": "S1", "title": "实现登录", "role": "dev"},
    ]}, tid="T2")
    assert draft["brief_version"] is None


# ---- approval comparison --------------------------------------------------


def test_draft_created_before_brief_upgrade_is_rejected_at_approval(conn):
    _set_brief(conn, 2)
    draft = _draft(conn)
    assert draft["brief_version"] == 2

    _set_brief(conn, 3)
    with pytest.raises(ConflictError) as exc:
        board.approve(conn, [draft["id"]], by="human")
    message = str(exc.value).lower()
    assert "brief changed" in message
    assert "regenerate" in message
    assert board.get_draft(conn, draft["id"])["status"] == "pending"
    assert conn.execute("SELECT COUNT(*) AS n FROM workflows").fetchone()["n"] == 0


def test_rebuilt_draft_at_new_version_is_approved(conn):
    _set_brief(conn, 2)
    stale = _draft(conn)
    _set_brief(conn, 3)
    board.reject(conn, stale["id"])

    fresh = _draft(conn)
    assert fresh["brief_version"] == 3
    out = board.approve(conn, [fresh["id"]], by="human")
    assert out["landed"] == [fresh["id"]]
    assert board.get_draft(conn, fresh["id"])["status"] == "approved"


def test_legacy_null_draft_is_not_blocked_by_version_change(conn):
    _set_brief(conn, 2)
    draft = _draft(conn)
    # Simulate a pre-migration draft that never recorded a version.
    conn.execute("UPDATE board_drafts SET brief_version=NULL WHERE id=?",
                 (draft["id"],))
    conn.commit()

    _set_brief(conn, 3)
    out = board.approve(conn, [draft["id"]], by="human")
    assert out["landed"] == [draft["id"]]


def test_agent_concrete_draft_update_rejected_after_brief_confirmed(conn):
    _task(conn, "T2")
    draft = _draft(conn, {"steps": [
        {"id": "S1", "title": "实现登录", "role": "dev"}]}, tid="T2")
    assert draft["brief_version"] is None
    _set_brief(conn, 1, tid="T2")
    with pytest.raises(ConflictError, match="Template/Meeple"):
        board.update_draft(
            conn, draft["id"], {"steps": [
                {"id": "S1", "title": "实现登录", "role": "dev"}]},
            by="human")
