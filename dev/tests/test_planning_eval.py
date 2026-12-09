"""T25 offline planning evaluation + production draft metrics (#82).

Public seams:
- ``planning_eval.evaluate`` / ``evaluate_case``: given fixtures and a variant,
  validate the recorded draft with strict schema + dry-run expansion and report
  first-pass validity, loop structure, expanded slices, prompt tokens and human
  scores. It never writes a production workflow.
- ``planning_eval.snapshot``: freeze the current planner prompt as a baseline.
- ``planning_eval.production_metrics``: draft rejection/rework/time-to-first-workflow.
- ``anvil eval planning snapshot|run|metrics``: local CLI, no model call.
"""
from __future__ import annotations

import json
import sqlite3

import pytest
from typer.testing import CliRunner

from anvil import config, db
from anvil.services import planning_eval, roles

runner = CliRunner()


def _seed_roles(conn):
    # Both the fixture-local (dev/qa/pm) and default-fixture (developer/tester/pm)
    # role slugs exist in the installed system.
    for slug in ("dev", "qa", "pm", "developer", "tester"):
        roles.create(conn, slug=slug, display_name=slug.upper(), definition={})


def _delivery(cycles: int = 2, *, missing_acceptance: bool = False) -> dict:
    cycle_specs = []
    for index in range(cycles):
        spec = {
            "key": f"c{index + 1}",
            "title": f"切片 {index + 1}",
            "delivers": [f"功能 {index + 1}"],
            "acceptance": [f"验收 {index + 1}"],
        }
        if missing_acceptance and index == 0:
            spec.pop("acceptance")
        cycle_specs.append(spec)
    return {
        "schema_version": 2,
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "roles": {
                    "implement": "dev", "verify": "qa",
                    "fix": "dev", "decide": "pm",
                },
                "cycles": cycle_specs,
                "body": [
                    {"id": "implement", "role": "dev"},
                    {"id": "verify", "role": "qa", "depends_on": ["implement"]},
                    {"id": "fix", "role": "dev", "depends_on": ["verify"]},
                    {"id": "decide", "role": "pm", "kind": "decision",
                     "depends_on": ["fix"], "on_reject": ["implement"]},
                ],
                "entry": ["数据可用"],
                "acceptance": ["整轮可演示"],
                "concurrency": "serial",
            },
        }],
    }


def _flat() -> dict:
    return {
        "schema_version": 2,
        "steps": [
            {"id": "s1", "title": "实现", "role": "dev",
             "acceptance": ["功能可用"]},
            {"id": "s2", "title": "验证", "role": "qa", "depends_on": ["s1"],
             "acceptance": ["验证通过"]},
        ],
    }


def _case(case_id: str = "synthetic-delivery",
          baseline: dict | None = None,
          candidate: dict | None = None) -> dict:
    return {
        "case_id": case_id,
        "brief": "合成简报：实现两个切片并验证。",
        "drafts": {
            "baseline": baseline or _delivery(4),
            "candidate": candidate or _delivery(2),
        },
        "human_scores": {"baseline": 3, "candidate": 5},
    }


# ---- evaluate_case -------------------------------------------------------


def test_case_reports_first_pass_structure_and_sizes(tmp_path):
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        _seed_roles(conn)
        result = planning_eval.evaluate_case(conn, _case(), "candidate")
        assert result["first_pass_valid"] is True, result["errors"]
        assert result["errors"] == []
        assert result["structure"]["loops"] == 1
        assert result["structure"]["max_depth"] == 1
        assert result["structure"]["body_sizes"] == [4]
        assert result["structure"]["cycles_declared"] == 2
        assert result["structure"]["expanded_slices"] == 8
        assert result["structure"]["delivers_complete"] is True
        assert result["prompt_tokens"] > 0
        assert result["human_score"] == 5
    finally:
        conn.close()


def test_invalid_draft_reports_field_path_and_zero_slices(tmp_path):
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        _seed_roles(conn)
        case = _case(candidate=_delivery(2, missing_acceptance=True))
        result = planning_eval.evaluate_case(conn, case, "candidate")
        assert result["first_pass_valid"] is False
        assert any("acceptance" in error for error in result["errors"])
        assert result["structure"]["expanded_slices"] == 0
    finally:
        conn.close()


def test_evaluate_compares_variants_and_writes_no_workflow(tmp_path):
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        _seed_roles(conn)
        report = planning_eval.evaluate(conn, [_case()])
        baseline = report["variants"]["baseline"]["summary"]
        candidate = report["variants"]["candidate"]["summary"]
        assert baseline["first_pass_rate"] == 1.0
        assert candidate["first_pass_rate"] == 1.0
        assert candidate["median_expanded_slices"] < baseline["median_expanded_slices"]
        assert candidate["human_score_avg"] > baseline["human_score_avg"]
        assert report["comparison"]["slices_not_higher_than_baseline"] is True
        assert conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM board_drafts").fetchone()[0] == 0
    finally:
        conn.close()


def test_evaluate_records_eval_run_and_never_executes(tmp_path):
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        _seed_roles(conn)
        report = planning_eval.evaluate(conn, [_case()])
        run_id = planning_eval.record_run(conn, report)
        row = conn.execute("SELECT * FROM eval_runs WHERE id=?", (run_id,)).fetchone()
        assert row["role_slug"] == planning_eval.ROLE_SLUG
        assert row["status"] == "done"
        assert json.loads(row["request_json"])["kind"] == "planning"
        assert conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0] == 0
    finally:
        conn.close()


# ---- snapshot ------------------------------------------------------------


def test_snapshot_freezes_baseline_and_reports_token_delta(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    # A deliberately larger legacy snapshot, as if the old prompt was a monolith.
    snapshot_dir = planning_eval.root_dir() / "snapshots"
    snapshot_dir.mkdir(parents=True)
    legacy = "旧版规划协议。\n" * 4000
    (snapshot_dir / "baseline.md").write_text(legacy, encoding="utf-8")
    info = planning_eval.snapshot_status()
    assert info["baseline_tokens"] == planning_eval.estimate_tokens(legacy)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        _seed_roles(conn)
        report = planning_eval.evaluate(conn, [_case()])
    finally:
        conn.close()
    delta = report["comparison"]["token_delta_percent"]
    assert delta < 0
    assert report["comparison"]["token_reduction"] > 0

    created = planning_eval.snapshot("candidate-freeze")
    assert created["tokens"] > 0
    assert (planning_eval.root_dir() / "snapshots" / "candidate-freeze.md").is_file()


def test_default_fixtures_are_replayable_offline(tmp_path):
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        _seed_roles(conn)
        report = planning_eval.evaluate(conn, planning_eval.default_fixtures())
        assert report["fixture_count"] >= 1
        assert report["variants"]["candidate"]["summary"]["first_pass_rate"] == 1.0
        assert conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0] == 0
    finally:
        conn.close()


# ---- production metrics --------------------------------------------------


def _insert_task(conn, tid: str, created_at: str) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?)", (tid, tid, "todo", created_at, created_at))


def _insert_draft(conn, did: str, task: str, status: str, created_at: str,
                  decided_at: str | None, kind: str = "workflow") -> None:
    conn.execute(
        "INSERT INTO board_drafts (id, goal, tree_json, status, created_at, "
        "decided_at, source_task, kind) VALUES (?,?,?,?,?,?,?,?)",
        (did, did, "{}", status, created_at, decided_at, task, kind))


def _insert_workflow(conn, wid: str, task: str, created_at: str) -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_at, "
        "updated_at) VALUES (?,?,?,?,?,?)",
        (wid, task, "{}", "running", created_at, created_at))


def test_production_metrics_draft_rejection_rework_and_latency(tmp_path):
    conn = db.connect(str(tmp_path / "metrics.db"))
    try:
        _insert_task(conn, "T1", "2026-01-01T00:00:00+00:00")
        _insert_task(conn, "T2", "2026-01-01T02:00:00+00:00")
        _insert_draft(conn, "D1", "T1", "rejected",
                      "2026-01-01T00:10:00+00:00", "2026-01-01T00:20:00+00:00")
        _insert_draft(conn, "D2", "T1", "approved",
                      "2026-01-01T00:20:00+00:00", "2026-01-01T00:25:00+00:00")
        _insert_draft(conn, "D3", "T2", "approved",
                      "2026-01-01T02:05:00+00:00", "2026-01-01T02:10:00+00:00")
        _insert_draft(conn, "D4", "T2", "rejected",
                      "2026-01-01T02:10:00+00:00", "2026-01-01T02:12:00+00:00",
                      kind="workflow_revision")
        _insert_workflow(conn, "W1", "T1", "2026-01-01T00:30:00+00:00")
        _insert_workflow(conn, "W2", "T2", "2026-01-01T02:15:00+00:00")
        conn.commit()

        metrics = planning_eval.production_metrics(conn)
        drafts = metrics["workflow_drafts"]
        assert drafts["total"] == 3
        assert drafts["approved"] == 2
        assert drafts["rejected"] == 1
        assert drafts["pending"] == 0
        assert metrics["draft_rejection_rate"] == pytest.approx(1 / 3, abs=1e-4)
        assert drafts["drafts_per_task"] == pytest.approx(1.5)
        assert metrics["rework"]["tasks_with_multiple_drafts"] == 1
        assert metrics["rework"]["rework_rate"] == pytest.approx(0.5)
        assert metrics["rework"]["revision_drafts"] == 1
        latency = metrics["time_to_first_workflow_seconds"]
        assert latency["n"] == 2
        assert latency["avg"] == pytest.approx((1800 + 900) / 2, abs=1)
        assert latency["median"] == pytest.approx(1350, abs=1)
    finally:
        conn.close()


def test_production_metrics_empty_database_is_zero(tmp_path):
    conn = db.connect(str(tmp_path / "empty.db"))
    try:
        metrics = planning_eval.production_metrics(conn)
        assert metrics["workflow_drafts"]["total"] == 0
        assert metrics["draft_rejection_rate"] == 0.0
        assert metrics["rework"]["rework_rate"] == 0.0
        assert metrics["time_to_first_workflow_seconds"]["n"] == 0
    finally:
        conn.close()


# ---- CLI -----------------------------------------------------------------


def _new_db(tmp_path) -> str:
    path = tmp_path / "cli.db"
    conn = db.connect(str(path))
    _seed_roles(conn)
    conn.close()
    return str(path)


def test_cli_snapshot_run_metrics(tmp_path):
    path = _new_db(tmp_path)
    snap = runner.invoke(
        planning_eval_cli(), ["eval", "planning", "snapshot",
                              "--label", "baseline", "--json"])
    assert snap.exit_code == 0, snap.output
    assert json.loads(snap.output)["tokens"] > 0

    run = runner.invoke(
        planning_eval_cli(), ["eval", "planning", "run",
                              "--db", path, "--json"])
    assert run.exit_code == 0, run.output
    payload = json.loads(run.output)
    assert payload["report"]["variants"]["candidate"]["summary"]
    assert payload["eval_run_id"]

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0] == 1
    finally:
        conn.close()

    metrics = runner.invoke(
        planning_eval_cli(), ["eval", "planning", "metrics",
                              "--db", path, "--json"])
    assert metrics.exit_code == 0, metrics.output
    assert json.loads(metrics.output)["workflow_drafts"]["total"] == 0


def test_cli_unknown_subaction_is_usage_error():
    result = runner.invoke(planning_eval_cli(), ["eval", "planning", "nope"])
    assert result.exit_code == 2
    assert "snapshot" in (result.output + getattr(result, "stderr", ""))


def planning_eval_cli():
    from anvil_cli.main import app
    return app
