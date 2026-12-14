"""#339: migration seals initial published snapshots and isolates unpinned legacy records.

These tests exercise the migration and evidence query seams at the highest
level: a migration seals each Role's currently effective content before the
pinned read path opens; legacy in-flight workflows and runs are marked
``unpinned`` (without a fabricated map or a backfilled digest); and unpinned
records never enter evaluation samples, performance/promotion evidence or
version attribution.
"""
from __future__ import annotations

import json

from anvil import config, db
from anvil.services import (
    role_evaluation,
    role_performance,
    role_space,
    roles,
    workflow_common,
)
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

SEAL_KEY = "schema.role_initial_publish_v1"
UNPINNED_KEY = "schema.unpinned_legacy_v1"

WF_ALPHA = {
    "steps": [
        {"id": "S1", "title": "第一步", "role": "alpha", "depends_on": []},
    ],
}


def _seed_role(conn, slug: str, body: str = "v1") -> None:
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


def _task(conn, tid: str, *, status: str = "todo", assignee: str | None = None) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,assignee,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?)", (tid, tid, status, assignee, now, now))
    conn.commit()


def _legacy_workflow(conn, wid: str = "W-OLD", tid: str = "T-OLD") -> str:
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, "{}", "running", now, now))
    conn.commit()
    return wid


def _legacy_run(conn, rid: str, role: str, tid: str, *,
                workflow_id: str | None = None,
                step_id: str | None = None) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
        "status, started_at) VALUES (?,?,?,?,?,?,?)",
        (rid, role, tid, workflow_id, step_id, "completed", now))
    conn.commit()


def _evaluation(conn, eid: str, role: str, tid: str, *,
                status: str = "scored", score: float | None = 4.0,
                snapshot_status: str | None = None) -> None:
    conn.execute(
        "INSERT INTO role_evaluations (id, task_id, role_slug, completion_key, "
        "completion_status, policy_kind, policy_version, status, system_score, "
        "system_confidence, breakdown_json, evidence_json, "
        "role_snapshot_status, created_at) "
        "VALUES (?,?,?,?,'done','executor','ree-v1',?,?,0.8,'{}','{}',?,?)",
        (eid, tid, role, f"done:{eid}", status, score, snapshot_status,
         now_iso()))
    conn.commit()


def _simulate_pre_339(conn) -> None:
    """Drop the #339 surfaces so the next connect re-runs their migration."""
    conn.execute("DELETE FROM settings WHERE key IN (?,?)", (SEAL_KEY, UNPINNED_KEY))
    for table in ("workflows", "role_evaluations"):
        columns = {row["name"] for row in conn.execute(
            f"PRAGMA table_info({table})").fetchall()}
        if "role_snapshot_status" in columns:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN role_snapshot_status")
    conn.commit()


def test_migration_seals_initial_snapshot_and_marks_legacy_unpinned(tmp_path):
    path = str(tmp_path / "legacy.db")
    conn = db.connect(path)
    try:
        _seed_role(conn, "alpha", "v1")
        _task(conn, "T-OLD")
        wid = _legacy_workflow(conn)
        _legacy_run(conn, "R-OLD", "alpha", "T-OLD", workflow_id=wid, step_id="S1")
        _evaluation(conn, "EV-OLD", "alpha", "T-OLD")
        _simulate_pre_339(conn)
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        # The startup seal is a services-layer entry point (the db layer must
        # not import services); app startup calls it after schema init.
        role_space.ensure_initial_published_snapshots(conn)
        # 1. Migration sealed the currently effective content as an initial
        #    published snapshot before the pinned read path opens.
        pointer = conn.execute(
            "SELECT * FROM role_publish_pointers WHERE role_slug='alpha'"
        ).fetchone()
        assert pointer is not None, "migration must seal the initial snapshot"
        published = conn.execute(
            "SELECT * FROM role_versions WHERE slug='alpha' AND kind='published' "
            "ORDER BY version DESC LIMIT 1").fetchone()
        assert published is not None
        assert int(pointer["version"]) == int(published["version"])
        assert pointer["manifest_digest"] == published["space_manifest_hash"]

        # 2. Legacy workflow: explicit unpinned state, never a fabricated map.
        wf_row = conn.execute(
            "SELECT role_snapshot_map, role_snapshot_status FROM workflows "
            "WHERE id=?", (wid,)).fetchone()
        assert wf_row["role_snapshot_map"] is None
        assert wf_row["role_snapshot_status"] == "unpinned"

        # 3. Legacy run: marked unpinned; today's files/digests are not
        #    backfilled into it.
        run_row = conn.execute(
            "SELECT role_snapshot_version, role_snapshot_digest, "
            "role_snapshot_status FROM runs WHERE id='R-OLD'").fetchone()
        assert run_row["role_snapshot_version"] is None
        assert run_row["role_snapshot_digest"] is None
        assert run_row["role_snapshot_status"] == "unpinned"

        # 4. Historical evaluation is diagnosable but explicitly unpinned.
        ev_row = conn.execute(
            "SELECT role_snapshot_status FROM role_evaluations "
            "WHERE id='EV-OLD'").fetchone()
        assert ev_row["role_snapshot_status"] == "unpinned"

        # 5. An in-flight legacy workflow keeps the legacy path even though the
        #    Role is now published: no hot switch to the just-sealed snapshot.
        run = runs_service.create_run(
            conn, "alpha", "T-OLD", step_id="S2", workflow_id=wid,
            origin="step")
        assert run["status"] == "created"
        assert run["role_snapshot_version"] is None
        assert run["role_snapshot_status"] == "unpinned"
    finally:
        conn.close()


def test_migration_seal_works_with_strategy_publishing_off(tmp_path, monkeypatch):
    """#333/#339: sealing already-effective content is administrative, not a
    Strategy candidate apply, so the default-off publishing flag must not
    block the migration baseline (and must not audit a blocked attempt)."""
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", False)
    assert config.ROLE_RSI_STRATEGY_PUBLISHING is False
    path = str(tmp_path / "seal-off.db")
    conn = db.connect(path)
    try:
        _seed_role(conn, "alpha", "v1")
        _simulate_pre_339(conn)
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        role_space.ensure_initial_published_snapshots(conn)
        pointer = conn.execute(
            "SELECT version, manifest_digest FROM role_publish_pointers "
            "WHERE role_slug='alpha'").fetchone()
        assert pointer is not None, "seal must work with Strategy publishing off"
        published = conn.execute(
            "SELECT COUNT(*) AS n FROM role_versions "
            "WHERE slug='alpha' AND kind='published'").fetchone()["n"]
        assert published == 1
        marker = conn.execute(
            "SELECT value FROM settings WHERE key=?", (SEAL_KEY,)).fetchone()
        assert marker is not None and marker["value"] == "1"
        blocked = conn.execute(
            "SELECT COUNT(*) AS n FROM audit "
            "WHERE action='rsi.strategy_publish_blocked'").fetchone()["n"]
        assert blocked == 0
    finally:
        conn.close()


def test_migration_does_not_reseal_an_already_published_role(tmp_path):
    path = str(tmp_path / "reseal.db")
    conn = db.connect(path)
    try:
        _seed_role(conn, "alpha", "v1")
        _simulate_pre_339(conn)
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        role_space.ensure_initial_published_snapshots(conn)
        first = dict(conn.execute(
            "SELECT * FROM role_publish_pointers WHERE role_slug='alpha'"
        ).fetchone())
        # A human edit after the initial seal must not be silently re-published
        # by a subsequent migration pass.
        home = config.AGENTS_DIR / "alpha"
        (home / "PRINCIPLES.md").write_text("准则 draft edit\n", encoding="utf-8")
        _simulate_pre_339(conn)
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        role_space.ensure_initial_published_snapshots(conn)
        second = dict(conn.execute(
            "SELECT * FROM role_publish_pointers WHERE role_slug='alpha'"
        ).fetchone())
        assert second["version"] == first["version"]
        assert second["manifest_digest"] == first["manifest_digest"]
        published_versions = [
            int(row["version"]) for row in conn.execute(
                "SELECT version FROM role_versions WHERE slug='alpha' "
                "AND kind='published' ORDER BY version").fetchall()]
        assert published_versions == [first["version"]]
    finally:
        conn.close()


def test_new_workflow_after_migration_uses_the_sealed_pinned_map(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    path = str(tmp_path / "new.db")
    conn = db.connect(path)
    try:
        _seed_role(conn, "alpha", "v1")
        _simulate_pre_339(conn)
    finally:
        conn.close()

    conn = db.connect(path)
    try:
        role_space.ensure_initial_published_snapshots(conn)
        _task(conn, "T-NEW")
        wf = wf_service.create_workflow(conn, "T-NEW", WF_ALPHA)
        row = conn.execute(
            "SELECT role_snapshot_map, role_snapshot_status FROM workflows "
            "WHERE id=?", (wf["id"],)).fetchone()
        stored = json.loads(row["role_snapshot_map"])
        assert stored["alpha"]["status"] == "pinned"
        assert stored["alpha"]["version"] is not None
        assert row["role_snapshot_status"] == "pinned"
        assert workflow_common.get_workflow(
            conn, wf["id"])["role_snapshot_status"] == "pinned"

        run = runs_service.create_run(
            conn, "alpha", "T-NEW", step_id="S1", workflow_id=wf["id"],
            origin="step")
        assert run["role_snapshot_status"] == "pinned"
        assert run["role_snapshot_version"] == stored["alpha"]["version"]
    finally:
        conn.close()


def test_unpinned_is_excluded_from_evaluation_and_promotion_evidence(tmp_path):
    conn = db.connect(str(tmp_path / "evidence.db"))
    try:
        now = now_iso()
        for tid in ("T-PIN", "T-OLD"):
            conn.execute(
                "INSERT INTO tasks (id,title,status,created_at,updated_at) "
                "VALUES (?,?,'done',?,?)", (tid, tid, now, now))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, "
            "role_space_version, role_snapshot_status, started_at) "
            "VALUES ('R-PIN','evo','T-PIN','completed',2,'pinned',?)", (now,))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, "
            "role_space_version, role_snapshot_status, started_at) "
            "VALUES ('R-OLD','evo','T-OLD','completed',1,'unpinned',?)", (now,))
        # A pinned and an unpinned workflow: only the pinned steps count.
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "role_snapshot_status, created_at, updated_at) "
            "VALUES ('W-PIN','T-PIN','{}','done','pinned',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "role_snapshot_status, created_at, updated_at) "
            "VALUES ('W-OLD','T-OLD','{}','done','unpinned',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, status, rework_count, kind, updated_at) "
            "VALUES ('W-PIN','S1','S1','evo','approved',0,'task',?)", (now,))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, status, rework_count, kind, updated_at) "
            "VALUES ('W-OLD','S1','S1','evo','failed',0,'task',?)", (now,))
        conn.commit()
        _evaluation(conn, "EV-PIN", "evo", "T-PIN", score=4.0,
                    snapshot_status="pinned")
        _evaluation(conn, "EV-OLD", "evo", "T-OLD", score=1.0,
                    snapshot_status="unpinned")

        # Promotion/performance evidence and version attribution use pinned
        # runs only; the unpinned legacy run is not attributable to v1 or v2.
        perf = role_performance.performance(conn, "evo")
        assert perf["runs"] == 1
        assert perf["tasks"] == 1
        assert perf["steps"]["total"] == 1
        assert perf["steps"]["failed"] == 0
        assert role_performance.performance(conn, "evo", version=2)["runs"] == 1
        assert role_performance.performance(conn, "evo", version=1)["runs"] == 0

        # Evaluation samples exclude unpinned rows at the query seam, without
        # deleting them.
        aggregate = role_evaluation.for_role(conn, "evo")
        assert aggregate["n"] == 1
        assert aggregate["scored"] == 1
        assert aggregate["mean"] == 4.0
        assert aggregate["excluded_unpinned"] == 1
        task_view = role_evaluation.for_task(conn, "T-OLD")
        assert len(task_view) == 1
        assert task_view[0]["role_snapshot_status"] == "unpinned"
    finally:
        conn.close()


def test_evaluation_of_legacy_workflow_records_no_version_attribution(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", True)
    conn = db.connect(str(tmp_path / "eval-unpinned.db"))
    try:
        now = now_iso()
        _task(conn, "T-OLD", status="done", assignee="evo")
        conn.execute(
            "INSERT INTO workflows (id, task_id, definition_json, status, "
            "role_snapshot_status, created_at, updated_at) "
            "VALUES ('W-OLD','T-OLD','{}','done','unpinned',?,?)", (now, now))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, "
            "role_slug, status, rework_count, kind, run_id, updated_at) "
            "VALUES ('W-OLD','S1','S1','evo','approved',0,'task','R-OLD',?)",
            (now,))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
            "status, role_space_version, role_snapshot_status, started_at, "
            "ended_at) VALUES ('R-OLD','evo','T-OLD','W-OLD','S1','completed',7,"
            "'unpinned',?,?)", (now, now))
        conn.commit()

        stored = role_evaluation.evaluate_task(
            conn, "T-OLD", completion_key="done:1", terminal_status="done")
        row = next(item for item in stored if item["role_slug"] == "evo")
        assert row["role_snapshot_status"] == "unpinned"
        # Version attribution is empty: an unpinned run's recorded version is
        # not a reliable answer to what content it read.
        assert row["role_space_version"] is None

        aggregate = role_evaluation.for_role(conn, "evo")
        assert aggregate["n"] == 0
        assert aggregate["excluded_unpinned"] == 1
    finally:
        conn.close()


def test_workflow_read_model_shows_unpinned_state(tmp_path):
    conn = db.connect(str(tmp_path / "read.db"))
    try:
        _task(conn, "T-OLD")
        wid = _legacy_workflow(conn)
        view = workflow_common.get_workflow(conn, wid)
        assert view["role_snapshot_map"] is None
        assert view["role_snapshot_status"] == "unpinned"
    finally:
        conn.close()
