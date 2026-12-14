"""P3 role-space switch/read-back tests (spec RSI-VER-006/007)."""
from __future__ import annotations

from anvil import config, db
from anvil.services import role_space, roles
from anvil.util import now_iso


def _seed(conn) -> None:
    roles.create(
        conn, slug="rsi-role", display_name="RSI 角色",
        definition={"runtime": {"id": "claude-code"},
                    "responsibilities": ["backend"]})
    home = config.AGENTS_DIR / "rsi-role"
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")
    card = home / "notes" / "memory" / "cards" / "rsi1.md"
    card.parent.mkdir(parents=True, exist_ok=True)
    card.write_text("RSI 卡 v1\n", encoding="utf-8")
    human = home / "notes" / "memory" / "cards" / "human1.md"
    human.write_text("人工卡\n", encoding="utf-8")
    conn.execute(
        "INSERT INTO notes (id, role_slug, path, content, created_at, kind, "
        "scope, origin, last_modified_by) VALUES (?,?,?,?,?,?,?,?,?)",
        ("N-RSI1", "rsi-role", "notes/memory/cards/rsi1.md", "RSI 卡 v1",
         now_iso(), "personal_lesson", "role", "rsi", "rsi"))
    conn.execute(
        "INSERT INTO notes (id, role_slug, path, content, created_at, kind, "
        "scope, origin, last_modified_by) VALUES (?,?,?,?,?,?,?,?,?)",
        ("N-H1", "rsi-role", "notes/memory/cards/human1.md", "人工卡",
         now_iso(), "note", "role", "human", "human"))
    conn.commit()


def _snapshot(conn, *, source="baseline", status="active", parent=None):
    return role_space.snapshot(
        conn, "rsi-role", kind="evolution", source=source, status=status,
        parent_version=parent, note="test")


def test_switch_moves_publish_pointer_without_rewriting_live_home(tmp_path):
    """#340/v1.86: applying an evolution version freezes it into a published
    snapshot and moves the default pointer; it never rewrites the live role
    home or archives cards."""
    conn = db.connect(str(tmp_path / "switch.db"))
    try:
        _seed(conn)
        v1 = _snapshot(conn)
        home = config.AGENTS_DIR / "rsi-role"
        # v2 changes strategy and adds an RSI card; human card is added after v1.
        (home / "instruction.md").write_text(
            "<!-- ANVIL:CHARTER:BEGIN -->\n身份\n<!-- ANVIL:CHARTER:END -->\n"
            "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v2\n<!-- ANVIL:STRATEGY:END -->\n",
            encoding="utf-8")
        extra = home / "notes" / "memory" / "cards" / "rsi2.md"
        extra.write_text("RSI 卡 v2\n", encoding="utf-8")
        conn.execute(
            "INSERT INTO notes (id, role_slug, path, content, created_at, kind, "
            "scope, origin, last_modified_by) VALUES (?,?,?,?,?,?,?,?,?)",
            ("N-RSI2", "rsi-role", "notes/memory/cards/rsi2.md", "RSI 卡 v2",
             now_iso(), "personal_lesson", "role", "rsi", "rsi"))
        human2 = home / "notes" / "memory" / "cards" / "human2.md"
        human2.write_text("新人工卡\n", encoding="utf-8")
        conn.commit()
        v2 = _snapshot(conn, source="rsi_promote", status="candidate",
                       parent=v1["version"])

        result = role_space.switch(conn, "rsi-role", v1["version"])
        # v1.86: switch publishes a new execution snapshot from v1's content.
        assert result["target_version"] == v1["version"]
        assert result["version"] != v1["version"]
        assert result["switched"] is True
        published_row = conn.execute(
            "SELECT kind, status FROM role_versions WHERE slug=? AND version=?",
            ("rsi-role", result["version"])).fetchone()
        assert published_row["kind"] == role_space.PUBLISHED_KIND
        assert published_row["status"] == "published"
        status = role_space.publish_status(conn, "rsi-role")
        assert status["published"]["version"] == result["version"]
        # Live files are untouched: execution reads the published snapshot.
        assert "策略 v2" in (home / "instruction.md").read_text(encoding="utf-8")
        assert (home / "notes/memory/cards/rsi2.md").read_text(
            encoding="utf-8") == "RSI 卡 v2\n"
        assert (home / "notes/memory/cards/human1.md").exists()
        assert (home / "notes/memory/cards/human2.md").exists()
        assert not (home / "notes/archive").exists()
        assert v2["status"] == "candidate"
        from anvil.services import governance
        actions = [r["action"] for r in governance.list_audit(
            conn, role="rsi-role")]
        assert "role.rollback" in actions
    finally:
        conn.close()


def test_switch_does_not_rewrite_live_human_edited_card(tmp_path):
    conn = db.connect(str(tmp_path / "partial.db"))
    try:
        _seed(conn)
        v1 = _snapshot(conn)
        home = config.AGENTS_DIR / "rsi-role"
        edited = home / "notes" / "memory" / "cards" / "rsi1.md"
        edited.write_text("人工改过的 RSI 卡\n", encoding="utf-8")
        conn.execute(
            "UPDATE notes SET last_modified_by='human' WHERE id='N-RSI1'")
        conn.commit()
        result = role_space.switch(conn, "rsi-role", v1["version"])
        assert edited.read_text(encoding="utf-8") == "人工改过的 RSI 卡\n"
        assert result["partial_restore"] is False
        assert result["restored_cards"] == 0
        assert role_space.publish_status(
            conn, "rsi-role")["published"]["version"] == result["version"]
    finally:
        conn.close()


def test_switch_publishes_execution_facts_for_pinned_runs(tmp_path, monkeypatch):
    """v1.86: promote -> switch -> create_run yields a run whose pinned snapshot
    authorizes knowledge and uses the tools captured at switch time.

    Regression: switching to a bare evolution snapshot left the pointer on a
    version with no retrieval index and no ``role_tools_json``, so pinned runs
    read no knowledge and fell back to live tools.
    """
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    from anvil.services import proposals, rsi

    conn = db.connect(str(tmp_path / "facts.db"))
    try:
        roles.create(
            conn, slug="facts-role", display_name="事实角色",
            definition={"runtime": {"id": "claude-code"},
                        "rsi": {"enabled": True},
                        "responsibilities": ["backend"],
                        "tools": {"allowlist": ["snapshot-tool"]}})
        home = config.AGENTS_DIR / "facts-role"
        (home / "instruction.md").write_text(
            "<!-- ANVIL:CHARTER:BEGIN -->\n身份 v1\n"
            "<!-- ANVIL:CHARTER:END -->\n"
            "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n"
            "<!-- ANVIL:STRATEGY:END -->\n", encoding="utf-8")
        (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")
        conn.commit()
        base = role_space.snapshot(
            conn, "facts-role", kind="evolution", source="baseline",
            status="active")

        # A real promote: the candidate appends an RSI knowledge card, which
        # also writes an active role-scoped note row.
        candidate = proposals.create_candidate(
            conn, "facts-role", cycle_id="C-1", tier="autonomous",
            base_version=base["version"], edits=[{
                "operator": "append_knowledge_card", "tier": "autonomous",
                "target": "memory_card",
                "path": "notes/memory/cards/fact2.md",
                "content_md": "先跑验收再提交",
                "portrait_refs": ["responsibilities[0]"],
                "diagnosis_ref": "verification_discipline",
                "evidence_refs": ["task:T-1"],
                "predicted_effect": {"dimension": "verification_discipline",
                                     "direction": "up", "magnitude": 0.1},
                "predicted_regressions": [],
            }])
        proposals.transition_candidate(conn, candidate["id"], "pending")
        baseline = role_space.baseline_snapshot(conn, "facts-role")
        conn.execute(
            "INSERT INTO eval_runs (id, role_slug, candidate_id, suite_id, "
            "baseline_digest, candidate_digest, suite_digest, "
            "eval_config_digest, verdict, status, created_at, finished_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("E-PROMOTE", "facts-role", candidate["id"], "",
             baseline["content_digest"], "sha256:candidate", "sha256:suite",
             "sha256:config", "promote", "done", now_iso(), now_iso()))
        conn.commit()
        proposals.attach_eval(conn, candidate["id"], "E-PROMOTE")
        target = rsi.promote_candidate(conn, candidate["id"], actor="human")

        switched = role_space.switch(conn, "facts-role", target["version"])
        assert switched["target_version"] == target["version"]
        published_version = switched["version"]

        from anvil.services import runs as runs_service
        run = runs_service.create_run(conn, "facts-role", None, prompt="hello")
        assert run["role_snapshot_version"] == published_version
        assert run["role_snapshot_digest"] == switched["manifest_digest"]
        role_space.verify_run_snapshot(
            conn, "facts-role", run["role_snapshot_version"],
            run["role_snapshot_digest"])

        note_id = conn.execute(
            "SELECT id FROM notes WHERE role_slug='facts-role' "
            "AND path='memory/cards/fact2.md'").fetchone()["id"]
        index = role_space.pinned_knowledge_index(conn, run["id"])
        assert index is not None
        assert index[role_space.KNOWLEDGE_SOURCE_NOTE], index
        assert note_id in index[role_space.KNOWLEDGE_SOURCE_NOTE]

        frozen = role_space.version_effective_config(
            conn, "facts-role", published_version)
        assert frozen["projection"]["tools"]["allowlist"] == ["snapshot-tool"]

        # A live tools edit after the switch must not change the pinned config.
        conn.execute(
            "UPDATE role_tools SET allowlist_json=? WHERE role_slug='facts-role'",
            ('["live-tool"]',))
        conn.commit()
        again = role_space.version_effective_config(
            conn, "facts-role", published_version)
        assert again["projection"]["tools"]["allowlist"] == ["snapshot-tool"]
        assert runs_service.get_snapshot(
            conn, run["id"])["projection"]["tools"]["allowlist"] == [
                "snapshot-tool"]
    finally:
        conn.close()


def test_switch_is_idempotent_for_already_published_content(tmp_path):
    conn = db.connect(str(tmp_path / "idem.db"))
    try:
        _seed(conn)
        v1 = _snapshot(conn)
        first = role_space.switch(conn, "rsi-role", v1["version"])
        second = role_space.switch(conn, "rsi-role", v1["version"])
        assert first["created"] is True
        assert second["created"] is False
        assert second["version"] == first["version"]
        assert second["switched"] is False
        assert role_space.publish_status(
            conn, "rsi-role")["published"]["version"] == first["version"]
    finally:
        conn.close()


def test_actual_performance_attributes_runs_to_version(tmp_path):
    conn = db.connect(str(tmp_path / "perf.db"))
    try:
        _seed(conn)
        v1 = _snapshot(conn)
        conn.execute(
            "INSERT INTO tasks (id, title, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?)", ("T-P", "任务", "done", now_iso(), now_iso()))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, origin, "
            "role_space_version, started_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
            ("R-P", "rsi-role", "T-P", "completed", "task", v1["version"],
             now_iso(), now_iso()))
        conn.execute(
            "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
            "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("rsi-role", "T-P", "R-P", 100, 50, 0, 0, now_iso()))
        conn.commit()
        perf = role_space.actual_performance(conn, "rsi-role", v1["version"])
        assert perf["runs"] == 1
        assert perf["tasks"] == 1
        assert perf["success_rate"] == 1.0
        assert perf["tokens"] == 150
    finally:
        conn.close()
