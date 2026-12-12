"""#337: every run consumes exactly one published snapshot (fail closed).

These tests exercise the run-creation snapshot seam and the materialized run
home the runtime reads. With snapshot pinning enabled, a run records the
published version + manifest digest, materializes that snapshot for execution,
ignores later live-file edits, and fails before any model call when the pinned
snapshot is missing or does not match its digest.
"""
from __future__ import annotations

from anvil import config, db
from anvil.services import role_space, roles


def _seed(conn, slug: str = "rsi-role") -> None:
    roles.create(
        conn, slug=slug, display_name="RSI 角色",
        definition={"runtime": {"id": "claude-code"},
                    "rsi": {"enabled": True}})
    home = config.AGENTS_DIR / slug
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份 v1\n<!-- ANVIL:CHARTER:END -->\n"
        "<!-- ANVIL:STRATEGY:BEGIN -->\n策略 v1\n<!-- ANVIL:STRATEGY:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")
    # A non-versioned runtime file that must keep working.
    (home / "profile.yaml").write_text("slug: rsi-role\n", encoding="utf-8")


def _conn(tmp_path, name: str = "pin.db"):
    return db.connect(str(tmp_path / name))


def _enable_pinning(monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    # Publishing is gated by #333; these tests set up a published snapshot.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)


def test_run_creation_records_published_snapshot_and_digest(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")

        from anvil.services import runs
        run = runs.create_run(conn, "rsi-role", None, prompt="hello")

        assert run["role_snapshot_version"] == published["version"]
        assert run["role_snapshot_digest"] == published["manifest_digest"]
    finally:
        conn.close()


def test_run_materialized_home_ignores_live_edits_after_creation(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    conn = _conn(tmp_path)
    db_path = str(tmp_path / "pin.db")
    try:
        _seed(conn)
        role_space.publish(conn, "rsi-role", actor="human")
        from anvil.services import runs
        run = runs.create_run(conn, "rsi-role", None, prompt="hello")

        home = role_space.run_home_for_row(conn, run)
        assert home == role_space.run_home_path("rsi-role", run["id"])
        assert (home / "instruction.md").is_file()
        assert "身份 v1" in (home / "instruction.md").read_text(encoding="utf-8")
        assert (home / "PRINCIPLES.md").read_text(encoding="utf-8") == "准则 v1\n"
        # Non-versioned runtime files are still copied and usable.
        assert (home / "profile.yaml").is_file()

        # Editing live Role files after creation cannot change the run.
        live = config.AGENTS_DIR / "rsi-role"
        (live / "instruction.md").write_text("身份 LIVE\n", encoding="utf-8")
        (live / "PRINCIPLES.md").write_text("准则 LIVE\n", encoding="utf-8")

        from anvil.graph import nodes
        assert nodes.project_run_by_path(db_path, run["id"]) is True
        projected = (home / "CLAUDE.md").read_text(encoding="utf-8")
        assert "身份 v1" in projected
        assert "准则 v1" in projected
        assert "LIVE" not in projected
    finally:
        conn.close()


def test_missing_published_snapshot_fails_closed_at_creation(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    conn = _conn(tmp_path)
    try:
        _seed(conn)  # role exists but was never published
        from anvil.services import runs

        run = runs.create_run(conn, "rsi-role", None, prompt="hello")

        assert run["status"] == "failed"
        assert run["failure_class"] == "role_snapshot_unavailable"
        assert run["role_snapshot_status"] == "unavailable"
        assert run["role_snapshot_version"] is None
        from anvil.services import governance
        actions = [r["action"] for r in governance.list_audit(conn, role="rsi-role")]
        assert "run.snapshot_unavailable" in actions
    finally:
        conn.close()


def test_published_role_pins_even_when_migration_flag_is_off(tmp_path, monkeypatch):
    # Publishing is the execution fact: a published Role always pins, even
    # before the migration switch is flipped.
    # Publishing itself is gated by #333, so enable it for this setup.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")
        from anvil.services import runs

        run = runs.create_run(conn, "rsi-role", None, prompt="hello")

        assert run["role_snapshot_version"] == published["version"]
        assert run["role_snapshot_digest"] == published["manifest_digest"]
    finally:
        conn.close()


def test_unpublished_role_keeps_legacy_path_when_flag_is_off(tmp_path):
    # Migration compatibility: an unmigrated Role (never published) keeps the
    # current live read path until the pinning switch is enabled.
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        from anvil.services import runs

        run = runs.create_run(conn, "rsi-role", None, prompt="hello")

        assert run["status"] == "created"
        assert run["role_snapshot_version"] is None
        assert run["role_snapshot_digest"] is None
    finally:
        conn.close()


def test_digest_mismatch_fails_closed_at_creation(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")
        # Point the publish pointer at a digest that no longer matches the
        # persisted manifest.
        conn.execute(
            "UPDATE role_publish_pointers SET manifest_digest=? WHERE role_slug=?",
            ("sha256:" + "0" * 64, "rsi-role"))
        conn.commit()
        from anvil.services import runs

        run = runs.create_run(conn, "rsi-role", None, prompt="hello")

        assert run["status"] == "failed"
        assert run["failure_class"] == "role_snapshot_unavailable"
        assert run["role_snapshot_version"] is None
        # The real published snapshot is untouched: publishing is not corrupted
        # by the failed run.
        assert role_space.verify_version(
            conn, "rsi-role", published["version"])["ok"] is True
    finally:
        conn.close()


def _seed_task(conn, tid: str = "T1") -> None:
    from anvil.util import now_iso
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES (?,?, 'todo',?,?)", (tid, "t", now, now))
    conn.commit()


def test_planner_run_pins_published_snapshot(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    conn = _conn(tmp_path)
    try:
        _seed(conn, slug="plan-role")
        published = role_space.publish(conn, "plan-role", actor="human")
        _seed_task(conn, "T1")
        from anvil.services import planning

        run = planning.start_planner_run(
            conn, str(tmp_path / "pin.db"), None, "T1", "plan-role")

        assert run["role_snapshot_version"] == published["version"]
        assert run["role_snapshot_digest"] == published["manifest_digest"]
    finally:
        conn.close()


def test_rsi_reflection_run_pins_and_reads_snapshot(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    monkeypatch.setattr(config, "ROLE_RSI_REFLECTION", True)
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")
        # Live edit after publish but before the reflection run: the prompt
        # must come from the published snapshot, not this draft.
        live = config.AGENTS_DIR / "rsi-role"
        (live / "instruction.md").write_text("身份 LIVE\n", encoding="utf-8")
        from anvil.services import rsi

        run = rsi.start_reflection(conn, "rsi-role")

        assert run is not None
        assert run["role_snapshot_version"] == published["version"]
        assert run["role_snapshot_digest"] == published["manifest_digest"]
        assert "身份 v1" in run["prompt"]
        assert "身份 LIVE" not in run["prompt"]
    finally:
        conn.close()


def test_workflow_snapshot_map_seam_accepts_supplied_snapshot(tmp_path):
    # #338 will persist a per-workflow role -> snapshot map. The seam accepts it
    # even when pinning is off and no publish pointer exists.
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        snap = role_space.snapshot(
            conn, "rsi-role", kind=role_space.PUBLISHED_KIND,
            source="workflow-pin", status="published")
        from anvil.services import runs

        run = runs.create_run(
            conn, "rsi-role", None, prompt="hello",
            workflow_snapshot_map={
                "rsi-role": {"version": snap["version"],
                             "manifest_digest": snap["manifest_hash"]},
            })

        assert run["role_snapshot_version"] == snap["version"]
        assert run["role_snapshot_digest"] == snap["manifest_hash"]
        assert run["role_snapshot_status"] == "pinned"
    finally:
        conn.close()


def test_workflow_snapshot_map_rejects_role_outside_map(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        from anvil.services import runs

        run = runs.create_run(
            conn, "rsi-role", None, prompt="hello",
            workflow_snapshot_map={"someone-else": {
                "version": 1, "manifest_digest": "sha256:deadbeef"}})

        assert run["status"] == "failed"
        assert run["failure_class"] == "role_snapshot_unavailable"
    finally:
        conn.close()


def test_run_detail_exposes_snapshot_identity(tmp_path, monkeypatch):
    _enable_pinning(monkeypatch)
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "rsi-role", actor="human")
        from anvil.services import runs
        run = runs.create_run(conn, "rsi-role", None, prompt="hello")

        detail = runs.get_run(conn, run["id"])
        assert detail["role_snapshot_version"] == published["version"]
        assert detail["role_snapshot_digest"] == published["manifest_digest"]
        from anvil.schemas import RunOut
        assert "role_snapshot_version" in RunOut.model_fields
        assert "role_snapshot_digest" in RunOut.model_fields
    finally:
        conn.close()
