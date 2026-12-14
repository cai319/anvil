"""RSI card identity/provenance (v1.85)."""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import role_space, roles, rsi
from anvil.services import rsi_operators


def _seed(conn) -> None:
    roles.create(conn, slug="rsi-id-role", display_name="RSI",
                 definition={"runtime": {"id": "claude-code"},
                             "rsi": {"enabled": True},
                             "responsibilities": ["backend"]})


def _item() -> dict:
    return {
        "scope": "role", "kind": "personal_lesson",
        "title": "先跑验收", "tldr": "提交前跑验收命令",
        "fields": {"use_when": "提交前"},
    }


def test_identical_knowledge_reuses_one_card(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_AUTONOMOUS_KNOWLEDGE", True)
    conn = db.connect(str(tmp_path / "identity.db"))
    try:
        _seed(conn)
        assert rsi._ingest_knowledge(conn, "rsi-id-role", "C-1", [_item()])[0] == 1
        assert rsi._ingest_knowledge(conn, "rsi-id-role", "C-2", [_item()])[0] == 1
        rows = conn.execute(
            "SELECT path, title, tldr, content_hash FROM notes "
            "WHERE role_slug='rsi-id-role' AND kind='personal_lesson'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["title"] == "先跑验收"
        assert rows[0]["tldr"] == "提交前跑验收命令"
        assert rows[0]["content_hash"]
        files = list((config.AGENTS_DIR / "rsi-id-role" / "notes/memory/cards").glob("*.md"))
        assert len(files) == 1
    finally:
        conn.close()


def test_rsi_card_appears_in_working_set(tmp_path, monkeypatch):
    import uuid
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_AUTONOMOUS_KNOWLEDGE", True)
    conn = db.connect(str(tmp_path / "ws.db"))
    slug = "rsi-ws-" + uuid.uuid4().hex[:8]
    try:
        roles.create(conn, slug=slug, display_name="RSI",
                     definition={"runtime": {"id": "claude-code"},
                                 "rsi": {"enabled": True},
                                 "responsibilities": ["backend"]})
        role_space.snapshot(conn, slug, kind="evolution", source="baseline",
                            status="active", force=True)
        assert rsi._ingest_knowledge(conn, slug, "C-1", [_item()])[0] == 1
        working = role_space.working_set(conn, slug)
        assert working["count"] == 1
        assert working["cards"][0]["path"].startswith("notes/memory/cards/")
    finally:
        conn.close()


def test_unsupported_note_kind_maps_to_personal_lesson(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_AUTONOMOUS_KNOWLEDGE", True)
    conn = db.connect(str(tmp_path / "kind.db"))
    try:
        _seed(conn)
        item = _item()
        item["kind"] = "convention"
        assert rsi._ingest_knowledge(conn, "rsi-id-role", "C-1", [item])[0] == 1
        row = conn.execute(
            "SELECT kind FROM notes WHERE role_slug='rsi-id-role'").fetchone()
        assert row["kind"] == "personal_lesson"
    finally:
        conn.close()


def test_memory_card_cannot_write_into_playbook_prefix():
    edit = {
        "operator": "append_knowledge_card", "tier": "autonomous",
        "target": "memory_card", "path": "notes/playbooks/x.md",
        "content_md": "x", "portrait_refs": ["responsibilities[0]"],
        "diagnosis_ref": "x", "predicted_effect": {"dimension": "x"},
    }
    with pytest.raises(ValueError):
        rsi_operators.validate_edits([edit])


def test_card_write_refuses_human_owned_path(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_AUTONOMOUS_KNOWLEDGE", True)
    conn = db.connect(str(tmp_path / "owned.db"))
    try:
        _seed(conn)
        conn.execute(
            "INSERT INTO notes (id, role_slug, path, content, created_at, kind, "
            "scope, status, origin, last_modified_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("N-H", "rsi-id-role", "memory/cards/human.md", "human",
             "2026-01-01T00:00:00+00:00", "personal_lesson", "role", "active",
             "human", "human"))
        conn.commit()
        with pytest.raises(ValueError):
            rsi._write_card(conn, "rsi-id-role", "notes/memory/cards/human.md",
                            "overwrite", cycle_id="C-1")
    finally:
        conn.close()
