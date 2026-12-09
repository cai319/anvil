"""Deliverable contract: declared steps, completeness, staleness, gates."""
from __future__ import annotations

from pathlib import Path

from anvil.db import connect
from anvil.services import deliverables
from anvil.services import task_readiness
from anvil.services import task_workspace
from anvil.services import workflow as wf_service
from anvil.util import jdumps, jloads, now_iso

from tests.conftest import seed_task_row


def _conn(tmp_path):
    return connect(str(tmp_path / "deliverables.db"))


def _workspace(tid: str) -> Path:
    root = task_workspace.path_for(tid)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _step(conn, tid: str, *, step_id: str = "S3", deliverables_json: str) -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO workflows (id, task_id, status, definition_json, created_at, updated_at) "
        "VALUES ('W-D', ?, 'running', '{}', ?, ?)", (tid, now, now))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "deliverables_json, status, updated_at) VALUES ('W-D', ?, '实现', 'dev', ?, 'running', ?)",
        (step_id, deliverables_json, now))
    conn.commit()


def test_materialize_declared_is_idempotent_and_snapshots_digest(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-S3")
        root = _workspace("T-S3")
        (root / "work" / "game").mkdir(parents=True)
        (root / "work" / "game" / "index.html").write_text(
            "<html>game</html>", encoding="utf-8")
        decl = [{"category": "source", "ref": "work/game"},
                {"category": "tests", "ref": "work/tests", "required": False}]
        step = {"step_id": "S3", "deliverables": decl}

        first = deliverables.materialize_declared(
            conn, "T-S3", step, created_by="dev")
        second = deliverables.materialize_declared(
            conn, "T-S3", step, created_by="dev")

        assert len(first) == 2
        assert second == []
        rows = conn.execute(
            "SELECT kind, ref, deliverable_category, digest FROM task_deliverables "
            "WHERE task_id='T-S3' ORDER BY ref").fetchall()
        assert [row["ref"] for row in rows] == ["work/game", "work/tests"]
        source = next(row for row in rows if row["ref"] == "work/game")
        assert source["kind"] == "artifact"
        assert source["deliverable_category"] == "source"
        assert source["digest"]
    finally:
        conn.close()


def test_completeness_covers_declared_categories(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-COMP")
        root = _workspace("T-COMP")
        (root / "work" / "game").mkdir(parents=True)
        (root / "work" / "game" / "index.html").write_text("x", encoding="utf-8")
        (root / "docs" / "spec").mkdir(parents=True)
        (root / "docs" / "spec" / "rules.md").write_text("r", encoding="utf-8")
        (root / "work" / "tests").mkdir(parents=True)
        (root / "work" / "tests" / "a.test.mjs").write_text("t", encoding="utf-8")
        (root / "docs" / "s6-release-note.md").write_text("run", encoding="utf-8")
        required = ["source", "design", "tests", "run_instructions"]
        decl = [{"category": category, "ref": ref} for category, ref in (
            ("source", "work/game"), ("design", "docs/spec"),
            ("tests", "work/tests"),
            ("run_instructions", "docs/s6-release-note.md"))]
        _step(conn, "T-COMP", deliverables_json=jdumps(decl))
        deliverables.materialize_declared(
            conn, "T-COMP", {"step_id": "S3", "deliverables": decl},
            created_by="dev")

        report = deliverables.completeness(conn, "T-COMP")

        assert report["required"] == required
        assert report["missing"] == []
        assert report["stale"] == []
        assert report["complete"] is True
        assert deliverables.deliverable_blockers(conn, "T-COMP") == []
    finally:
        conn.close()


def test_completeness_reports_missing_and_stale(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-MISS")
        root = _workspace("T-MISS")
        (root / "work" / "game").mkdir(parents=True)
        (root / "work" / "game" / "index.html").write_text("v1", encoding="utf-8")
        decl = [{"category": "source", "ref": "work/game"},
                {"category": "design", "ref": "docs/spec"}]
        _step(conn, "T-MISS", deliverables_json=jdumps(decl))
        created = deliverables.materialize_declared(
            conn, "T-MISS", {"step_id": "S3", "deliverables": decl},
            created_by="dev")
        # design ref does not exist -> a materialized row with no coverage.
        for item in created:
            conn.execute("DELETE FROM task_deliverables WHERE id=?",
                         (item["id"],))
        conn.commit()

        report = deliverables.completeness(conn, "T-MISS")
        assert "source" in report["missing"]
        assert "design" in report["missing"]
        assert "deliverables_missing" in " ".join(
            deliverables.deliverable_blockers(conn, "T-MISS"))

        # Materialize source, then change the directory -> stale.
        deliverables.materialize_declared(
            conn, "T-MISS", {"step_id": "S3",
                             "deliverables": [{"category": "source",
                                               "ref": "work/game"}]},
            created_by="dev")
        (root / "work" / "game" / "index.html").write_text("v2", encoding="utf-8")
        report = deliverables.completeness(conn, "T-MISS")
        assert any(entry["ref"] == "work/game" for entry in report["stale"])
        assert "deliverables_stale" in " ".join(
            deliverables.deliverable_blockers(conn, "T-MISS"))
    finally:
        conn.close()


def test_final_review_is_blocked_by_missing_core_deliverables(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-GATE")
        conn.execute("UPDATE tasks SET status='in_review' WHERE id='T-GATE'")
        root = _workspace("T-GATE")
        (root / "work" / "game").mkdir(parents=True)
        (root / "work" / "game" / "index.html").write_text("x", encoding="utf-8")
        _step(conn, "T-GATE", deliverables_json=jdumps([
            {"category": "source", "ref": "work/game"},
            {"category": "design", "ref": "docs/spec"}]))
        conn.execute("UPDATE workflows SET status='done' WHERE id='W-D'")
        conn.commit()

        readiness = task_readiness.evaluate_task_readiness(
            conn, "T-GATE", task_readiness.ReadinessPhase.FINAL_REVIEW)

        codes = [blocker.code for blocker in readiness.blockers]
        assert "deliverables_missing" in codes
    finally:
        conn.close()


def test_assessment_task_infers_no_product_categories(tmp_path):
    """Audit/test tasks: target code, PoC scripts and reports are not 'source'."""
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-AUDIT")
        root = _workspace("T-AUDIT")
        (root / "target" / "app").mkdir(parents=True)
        (root / "target" / "app" / "main.py").write_text("x=1", encoding="utf-8")
        (root / "work" / "s5-verify").mkdir(parents=True)
        (root / "work" / "s5-verify" / "poc.py").write_text("poc", encoding="utf-8")
        (root / "docs").mkdir(parents=True)
        (root / "docs" / "report.md").write_text("report", encoding="utf-8")

        report = deliverables.completeness(conn, "T-AUDIT")

        assert report["required"] == []
        assert report["complete"] is True
        assert deliverables.deliverable_blockers(conn, "T-AUDIT") == []
    finally:
        conn.close()


def test_legacy_software_task_still_requires_source(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-LEGACY")
        root = _workspace("T-LEGACY")
        (root / "work" / "game" / "src").mkdir(parents=True)
        (root / "work" / "game" / "src" / "engine.js").write_text(
            "export {}", encoding="utf-8")

        report = deliverables.completeness(conn, "T-LEGACY")

        assert "source" in report["required"]
        assert "source" in report["missing"]
        assert "deliverables_missing" in deliverables.deliverable_blockers(
            conn, "T-LEGACY")[0]
    finally:
        conn.close()


def test_normalize_declarations_keeps_required_kind_and_drops_noise():
    raw = [
        {"category": "source", "ref": " work/game ", "required": False,
         "kind": "artifact", "title": "游戏", "noise": 1},
        {"category": "bogus", "ref": "x"},
        {"category": "tests", "ref": ""},
        "legacy-path",
    ]

    assert deliverables.normalize_declarations(raw) == [{
        "category": "source",
        "ref": "work/game",
        "required": False,
        "kind": "artifact",
        "title": "游戏",
    }]


def test_uncarried_declarations_requires_every_replicated_row():
    source = [{"id": "implement", "deliverables": [
        {"category": "source", "ref": "work/game"}]}]
    rows = [
        {"body_step_id": "implement", "deliverables": [
            {"category": "source", "ref": "work/game"}]},
        {"body_step_id": "implement", "deliverables": []},
    ]

    assert deliverables.uncarried_declarations(
        source, rows,
        source_id=lambda step: step.get("id"),
        compiled_id=lambda step: step.get("body_step_id"),
    ) == ["implement"]
    assert deliverables.uncarried_declarations(
        source, rows[:1],
        source_id=lambda step: step.get("id"),
        compiled_id=lambda step: step.get("body_step_id"),
    ) == []


def test_lost_source_declarations_walks_loop_body_and_slices():
    loop_definition = {"steps": [{
        "id": "deliver",
        "loop": {"body": [{
            "id": "implement",
            "deliverables": [{"category": "report", "ref": "docs/report.md"}],
        }]},
    }]}
    assert deliverables.lost_source_declarations(loop_definition, [{
        "deliverables": [{"category": "report", "ref": "docs/report.md"}],
    }]) == []
    assert deliverables.lost_source_declarations(loop_definition, []) == [
        ("report", "docs/report.md")]

    slice_definition = {"slices": [{
        "id": "A",
        "execute_steps": [{
            "deliverables": [{"category": "source", "ref": "src/app.py"}],
        }],
    }]}
    assert deliverables.lost_source_declarations(slice_definition, []) == [
        ("source", "src/app.py")]


def test_revision_generated_step_keeps_declarations(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-REV")
        wf = wf_service.create_workflow(
            conn, "T-REV", {"steps": [{"id": "S1", "title": "x", "role": "dev"}]},
            enforce_role_coverage=False)
        wf_service._insert_revision_steps(conn, wf["id"], [{
            "id": "R1", "title": "新增", "role": "dev",
            "subagent_hint": False, "depends_on": [], "acceptance": [],
            "kind": "task",
            "deliverables": [{"category": "source", "ref": "src/app.py"}],
        }], now_iso())
        conn.commit()

        row = conn.execute(
            "SELECT deliverables_json FROM workflow_steps "
            "WHERE workflow_id=? AND step_id='R1'", (wf["id"],)).fetchone()
        assert jloads(row["deliverables_json"], []) == [{
            "category": "source", "ref": "src/app.py", "required": True}]
    finally:
        conn.close()
