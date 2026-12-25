"""Deliverable contract: declared steps, completeness, staleness, gates."""
from __future__ import annotations

from pathlib import Path

import pytest

from anvil.db import connect
from anvil.services import deliverables
from anvil.services import task_readiness
from anvil.services import task_workspace
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, jdumps, jloads, now_iso

from tests.conftest import seed_task_row


def _conn(tmp_path):
    return connect(str(tmp_path / "deliverables.db"))


def _workspace(tid: str) -> Path:
    root = task_workspace.path_for(tid)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _register_run(conn, tid: str, root: Path) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, worktree_path) "
        "VALUES ('R-proof', 'editor', ?, ?)", (tid, str(root)))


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


def test_contract_rejects_ambiguous_source_before_writing_any_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        tid = "T-proof"
        seed_task_row(conn, tid)
        workspace = _workspace(tid)
        run = tmp_path / "proofreading"
        run.mkdir()
        _register_run(conn, tid, run)
        (workspace / "notes.md").write_text("notes")
        (workspace / "draft.md").write_text("draft")
        (run / "draft.md").write_text("corrected")
        step = {"step_id": "S3", "deliverables": [
            {"category": "report", "ref": "notes.md"},
            {"category": "report", "ref": "draft.md"},
        ]}
        with pytest.raises(ConflictError, match="^deliverable_source_ambiguous"):
            deliverables.materialize_declared(conn, tid, step, run_id="R-proof")
        assert deliverables.explicit_entries(conn, tid) == []
        # A caller's pending writes must survive the failed submission.
        (run / "draft.md").write_text("draft")
        with pytest.raises(ConflictError, match="^deliverable_source_ambiguous"):
            deliverables.resolve_contract_deliverable(
                conn, tid, "draft.md", run_id="R-proof")
    finally:
        conn.close()


def test_contract_accepts_one_source_and_respects_task_scope(tmp_path):
    conn = _conn(tmp_path)
    try:
        tid = "T-proof"
        seed_task_row(conn, tid)
        workspace = _workspace(tid)
        run = tmp_path / "proofreading"
        run.mkdir()
        _register_run(conn, tid, run)

        def resolve(ref="draft.md"):
            return deliverables.resolve_contract_deliverable(
                conn, tid, ref, run_id="R-proof")

        (run / "draft.md").write_text("corrected")
        assert resolve()["path"] == str((run / "draft.md").resolve())
        assert not deliverables.resolve_contract_deliverable(
            conn, "T-other", "draft.md", run_id="R-proof")["exists"]
        (workspace / "draft.md").write_text("draft")
        assert resolve(str(workspace / "draft.md"))["exists"]
        (run / "draft.md").unlink()
        assert resolve()["path"] == str((workspace / "draft.md").resolve())
        conn.execute("UPDATE runs SET worktree_path=? WHERE id='R-proof'",
                     (str(workspace),))
        assert resolve()["exists"]
    finally:
        conn.close()


@pytest.mark.parametrize("method", ["open", "iterdir"])
def test_contract_directory_rejects_unreadable_child(tmp_path, monkeypatch, method):
    conn = _conn(tmp_path)
    try:
        root = _workspace("T-proof") / "proofs"
        folder = root / "chapter"
        folder.mkdir(parents=True)
        child = folder / "draft.md"
        child.write_text("draft")
        original = getattr(Path, method)
        unreadable = child if method == "open" else folder

        def read(path, *args, **kwargs):
            if path == unreadable:
                raise PermissionError("unreadable draft")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, method, read)
        state = deliverables.resolve_contract_deliverable(conn, "T-proof", "proofs")
        assert not state["exists"]
        assert state["digest"] is None
    finally:
        conn.close()


@pytest.mark.parametrize("kind", ["file", "artifact"])
def test_missing_local_ref_without_digest_does_not_cover_category(
        tmp_path, monkeypatch, kind):
    conn = _conn(tmp_path)
    try:
        tid = "T-proof"
        seed_task_row(conn, tid)
        decl = [{"category": "report", "ref": "draft", "kind": kind}]
        _step(conn, tid, deliverables_json=jdumps(decl))
        deliverables.materialize_declared(
            conn, tid, {"step_id": "S3", "deliverables": decl})
        item, = deliverables.explicit_entries(conn, tid)
        assert item["digest"] is None
        assert deliverables.item_stale(conn, tid, item) == (True, "missing")
        report = deliverables.completeness(conn, tid)
        assert report["missing"] == ["report"]
        assert report["stale"] == [{"ref": "draft", "reason": "missing"}]
        draft = _workspace(tid) / "draft"
        if kind == "file":
            draft.write_text("corrected")
        else:
            draft.mkdir()
        monkeypatch.setattr(deliverables, "_snapshot_digest",
                            lambda path: pytest.fail("no digest to compare"))
        assert deliverables.completeness(conn, tid)["complete"]
        for other_kind in ("url", "note"):
            assert deliverables.item_stale(
                conn, tid, {"kind": other_kind, "ref": "nonlocal"}) == (False, None)
    finally:
        conn.close()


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
        assert "deliverables_missing" in {
            blocker.code for blocker in
            deliverables.deliverable_blockers(conn, "T-MISS")}

        # Materialize source, then change the directory -> stale.
        deliverables.materialize_declared(
            conn, "T-MISS", {"step_id": "S3",
                             "deliverables": [{"category": "source",
                                               "ref": "work/game"}]},
            created_by="dev")
        (root / "work" / "game" / "index.html").write_text("v2", encoding="utf-8")
        report = deliverables.completeness(conn, "T-MISS")
        assert any(entry["ref"] == "work/game" for entry in report["stale"])
        assert "deliverables_stale" in {
            blocker.code for blocker in
            deliverables.deliverable_blockers(conn, "T-MISS")}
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
        assert deliverables.deliverable_blockers(
            conn, "T-LEGACY")[0].code == "deliverables_missing"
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


def _workflow_step(conn, tid: str, *, wid: str, step_id: str = "S3",
                   deliverables_json: str = "[]", status: str = "done",
                   created_at: str = "2026-01-01T00:00:00+00:00") -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, status, definition_json, "
        "created_at, updated_at) VALUES (?,?,?,'{}',?,?)",
        (wid, tid, status, created_at, created_at))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "deliverables_json, status, updated_at) "
        "VALUES (?,?,'实现','dev',?,?,?)",
        (wid, step_id, deliverables_json, status, created_at))
    conn.commit()


def test_completeness_scopes_to_the_requested_workflow(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-SCOPE")
        _workflow_step(
            conn, "T-SCOPE", wid="W1", step_id="S1",
            deliverables_json=jdumps([
                {"category": "design", "ref": "docs/spec"}]),
            created_at="2026-01-01T00:00:00+00:00")
        _workflow_step(
            conn, "T-SCOPE", wid="W2", step_id="S2",
            deliverables_json=jdumps([
                {"category": "source", "ref": "src/app"}]),
            created_at="2026-01-02T00:00:00+00:00")
        root = _workspace("T-SCOPE")
        (root / "docs" / "spec").mkdir(parents=True)
        (root / "docs" / "spec" / "rules.md").write_text(
            "spec", encoding="utf-8")
        now = now_iso()
        conn.execute(
            "INSERT INTO task_deliverables (id, task_id, workflow_id, kind, "
            "title, description, ref, digest, deliverable_category, "
            "created_by, created_at, updated_at) "
            "VALUES ('dlv_w2','T-SCOPE','W2','artifact','spec','',"
            "'docs/spec',NULL,'design','human',?,?)", (now, now))
        conn.commit()

        default = deliverables.completeness(conn, "T-SCOPE")
        assert default["workflow_id"] == "W2"
        assert default["required"] == ["source"]

        scoped = deliverables.completeness(conn, "T-SCOPE", workflow_id="W1")
        assert scoped["workflow_id"] == "W1"
        assert scoped["required"] == ["design"]
        assert scoped["declared"][0]["step_id"] == "S1"
        # W2 的显式交付件不能替 W1 的执行范围充数。
        assert "design" in scoped["missing"]
    finally:
        conn.close()


def test_deliverable_blockers_are_typed_and_scoped(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-SCOPE-B")
        _workflow_step(
            conn, "T-SCOPE-B", wid="W1", step_id="S1",
            deliverables_json=jdumps([
                {"category": "design", "ref": "docs/spec"}]),
            created_at="2026-01-01T00:00:00+00:00")
        _workflow_step(
            conn, "T-SCOPE-B", wid="W2", step_id="S2",
            deliverables_json=jdumps([
                {"category": "source", "ref": "src/app"}]),
            created_at="2026-01-02T00:00:00+00:00")

        scoped = deliverables.deliverable_blockers(
            conn, "T-SCOPE-B", workflow_id="W1")
        assert [b.code for b in scoped] == ["deliverables_missing"]
        assert scoped[0].evidence == {
            "workflow_id": "W1", "missing": ["design"]}

        default = deliverables.deliverable_blockers(conn, "T-SCOPE-B")
        assert default[0].evidence["workflow_id"] == "W2"
    finally:
        conn.close()


def test_final_review_uses_the_scoped_workflow_contract(tmp_path):
    conn = _conn(tmp_path)
    try:
        seed_task_row(conn, "T-SCOPE-R")
        conn.execute(
            "UPDATE tasks SET status='in_review' WHERE id='T-SCOPE-R'")
        _workflow_step(
            conn, "T-SCOPE-R", wid="W1", step_id="S1",
            deliverables_json=jdumps([
                {"category": "design", "ref": "docs/spec"}]),
            created_at="2026-01-01T00:00:00+00:00")
        _workflow_step(
            conn, "T-SCOPE-R", wid="W2", step_id="S2",
            created_at="2026-01-02T00:00:00+00:00")

        scoped = task_readiness.evaluate_task_readiness(
            conn, "T-SCOPE-R", task_readiness.ReadinessPhase.FINAL_REVIEW,
            workflow_id="W1")
        codes = [b.code for b in scoped.blockers]
        assert "deliverables_missing" in codes
        blocker = next(
            b for b in scoped.blockers if b.code == "deliverables_missing")
        assert blocker.evidence["workflow_id"] == "W1"

        latest = task_readiness.evaluate_task_readiness(
            conn, "T-SCOPE-R", task_readiness.ReadinessPhase.FINAL_REVIEW)
        assert "deliverables_missing" not in [
            b.code for b in latest.blockers]
    finally:
        conn.close()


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


def test_snapshots_are_scoped_to_execution_and_keep_versions(tmp_path, monkeypatch):
    import hashlib
    from unittest.mock import patch

    monkeypatch.setattr(task_workspace, "path_for", lambda tid: tmp_path)
    conn = _conn(tmp_path)
    try:
        tid = "T-scoped"
        seed_task_row(conn, tid)
        ref = "report.md"
        file = tmp_path / ref
        file.write_text("first")
        step = {"step_id": "S3", "deliverables": [
            {"category": "design", "ref": ref}]}
        _step(conn, tid, deliverables_json=jdumps(step["deliverables"]))
        conn.execute("UPDATE workflows SET status='done' WHERE id='W-D'")
        conn.execute(
            "INSERT INTO workflows (id, task_id, status, definition_json, "
            "created_at, updated_at, execution_no) "
            "VALUES ('W2', ?, 'running', '{}', ?, ?, 2)", (tid, now_iso(), now_iso()))
        conn.commit()

        def submit(wid):
            states = {ref: deliverables.resolve_contract_deliverable(conn, tid, ref)}
            return deliverables.materialize_declared(
                conn, tid, step, workflow_id=wid, contract_states=states)

        with patch.object(deliverables, "_snapshot_digest",
                          wraps=deliverables._snapshot_digest) as digest:
            assert len(submit("W-D")) == 1
            assert digest.call_count == 1
        assert len(submit("W2")) == 1
        assert submit("W2") == []
        conn.commit()

        file.write_text("second")
        assert len(submit("W2")) == 1
        conn.rollback()
        assert len(submit("W2")) == 1
        assert submit("W2") == []
        for wid, texts in (("W-D", ["first"]), ("W2", ["first", "second"])):
            rows = deliverables.explicit_entries(conn, tid, workflow_id=wid)
            assert [r["digest"] for r in rows] == [
                hashlib.sha256(t.encode()).hexdigest() for t in texts]
            assert all(r["deliverable_category"] == "design" for r in rows)
            current = deliverables.collect_merged(conn, tid, workflow_id=wid)
            assert [r["digest"] for r in current] == [rows[-1]["digest"]]
    finally:
        conn.close()
