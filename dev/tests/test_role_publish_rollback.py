"""#340: rollback moves the publish pointer; in-flight workflow maps never move.

Publishing and rollback change only the default snapshot a *new* workflow
captures. An already-created workflow keeps its persisted role->snapshot map,
and rollback must not rewrite the live role home (that was the old
execution-affecting behaviour).
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from anvil.services import governance, role_space, roles
from anvil.services import runs as runs_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

@pytest.fixture(autouse=True)
def _strategy_publishing(monkeypatch):
    # Publishing is gated by #333; these tests exercise the publish/rollback
    # seam and set up published snapshots.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    # New workflows pin only after the explicit read-path cutover.
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)


WF_ALPHA = {
    "steps": [
        {"id": "S1", "title": "第一步", "role": "alpha", "depends_on": []},
        {"id": "S2", "title": "第二步", "role": "alpha", "depends_on": ["S1"]},
    ],
}


def _seed_role(conn, slug: str = "alpha", body: str = "v1") -> None:
    roles.create(
        conn, slug=slug, display_name=slug,
        definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / slug
    home.mkdir(parents=True, exist_ok=True)
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n"
        f"身份 {body}\n"
        "<!-- ANVIL:CHARTER:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text(f"准则 {body}\n", encoding="utf-8")


def _bump(conn, slug: str, body: str) -> dict:
    home = config.AGENTS_DIR / slug
    (home / "PRINCIPLES.md").write_text(f"准则 {body}\n", encoding="utf-8")
    return role_space.publish(conn, slug, actor="human")


def _stored_map(conn, wid: str) -> dict:
    row = conn.execute(
        "SELECT role_snapshot_map FROM workflows WHERE id=?", (wid,)).fetchone()
    raw = row["role_snapshot_map"]
    return json.loads(raw) if raw else {}


def _task(conn, tid: str) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?,'todo',?,?)", (tid, "任务", now, now))
    conn.commit()


def test_rollback_to_evolution_target_publishes_execution_facts(tmp_path):
    """v1.86: rolling back to a bare evolution snapshot freezes it into a
    published snapshot (retrieval + tools) before moving the pointer."""
    conn = db.connect(str(tmp_path / "rollback-evo.db"))
    try:
        _seed_role(conn)
        role_space.publish(conn, "alpha", actor="human")
        target = role_space.snapshot(
            conn, "alpha", kind="evolution", source="rsi_promote",
            status="active",
            file_overrides={"PRINCIPLES.md": "准则 rollback\n".encode("utf-8")})
        result = role_space.rollback(conn, "alpha", target["version"],
                                     actor="human")
        assert result["target_version"] == target["version"]
        assert result["version"] != target["version"]
        assert result["created"] is True
        row = conn.execute(
            "SELECT kind, status, role_tools_json FROM role_versions "
            "WHERE slug='alpha' AND version=?", (result["version"],)).fetchone()
        assert row["kind"] == role_space.PUBLISHED_KIND
        assert row["status"] == "published"
        assert row["role_tools_json"] is not None
        assert role_space.verify_version(
            conn, "alpha", result["version"])["ok"] is True
        assert role_space.publish_status(
            conn, "alpha")["published"]["version"] == result["version"]
        actions = [r for r in governance.list_audit(conn, role="alpha")
                   if r["action"] == "role.rollback"]
        assert actions[0]["payload"]["target_version"] == target["version"]
        assert actions[0]["payload"]["version"] == result["version"]
    finally:
        conn.close()


def test_rollback_changes_only_new_workflow_defaults(tmp_path):
    conn = db.connect(str(tmp_path / "rollback.db"))
    try:
        _seed_role(conn)
        pub_a = role_space.publish(conn, "alpha", actor="human")
        _task(conn, "T1")
        wf_a = wf_service.create_workflow(conn, "T1", WF_ALPHA)
        assert _stored_map(conn, wf_a["id"])["alpha"]["version"] == pub_a["version"]

        pub_b = _bump(conn, "alpha", "v2")
        assert pub_b["version"] != pub_a["version"]
        _task(conn, "T2")
        wf_b = wf_service.create_workflow(conn, "T2", WF_ALPHA)
        assert _stored_map(conn, wf_b["id"])["alpha"]["version"] == pub_b["version"]

        # Roll back the *default snapshot* to A.
        result = role_space.rollback(conn, "alpha", pub_a["version"],
                                     actor="human")
        assert result["version"] == pub_a["version"]
        assert result["previous_version"] == pub_b["version"]
        status = role_space.publish_status(conn, "alpha")
        assert status["published"]["version"] == pub_a["version"]
        assert status["published"]["manifest_digest"] == pub_a["manifest_digest"]

        # Existing workflows keep the map they were created with, and a run
        # created after the rollback still resolves that map.
        assert _stored_map(conn, wf_a["id"])["alpha"]["version"] == pub_a["version"]
        assert _stored_map(conn, wf_b["id"])["alpha"]["version"] == pub_b["version"]
        run_b = runs_service.create_run(
            conn, "alpha", "T2", step_id="S1", workflow_id=wf_b["id"],
            origin="step")
        assert run_b["role_snapshot_version"] == pub_b["version"]
        assert run_b["role_snapshot_digest"] == pub_b["manifest_digest"]

        # A workflow created after the rollback captures A again.
        _task(conn, "T3")
        wf_c = wf_service.create_workflow(conn, "T3", WF_ALPHA)
        assert _stored_map(conn, wf_c["id"])["alpha"]["version"] == pub_a["version"]
        run_c = runs_service.create_run(
            conn, "alpha", "T3", step_id="S1", workflow_id=wf_c["id"],
            origin="step")
        assert run_c["role_snapshot_version"] == pub_a["version"]

        # Rollback never rewrites the live role home.
        assert (config.AGENTS_DIR / "alpha" / "PRINCIPLES.md").read_text(
            encoding="utf-8") == "准则 v2\n"

        actions = governance.list_audit(conn, role="alpha")
        rolled = [r for r in actions if r["action"] == "role.rollback"]
        assert rolled, "rollback must be visible in the audit timeline"
        assert rolled[0]["payload"]["version"] == pub_a["version"]
        assert rolled[0]["payload"]["previous_version"] == pub_b["version"]
    finally:
        conn.close()
