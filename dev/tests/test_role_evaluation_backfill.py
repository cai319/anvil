"""REE-SHADOW ticket 10: repeatable shadow backfill and calibration report.

The tool must:

- pick the most recent terminal tasks (default 50);
- compute evaluations through the normal ``role_evaluation.evaluate_task`` seam
  with an explicit terminal completion key/status;
- be idempotent (a second run never duplicates rows for the same key);
- respect ``ROLE_EVALUATION_ENABLED`` unless explicitly forced for the run;
- write the report to the OS temp dir or an explicit output path, never the
  repo;
- report score distribution, insufficient ratio, infrastructure/harness
  exclusions, policy kinds, low-confidence ratio and per-role summaries.
"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from anvil import config, db  # noqa: E402
from anvil.services import role_evaluation  # noqa: E402
from scripts import role_evaluation_backfill as backfill  # noqa: E402

NOW = "2026-12-12T00:00:00+00:00"


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _task(conn, tid: str, *, status: str = "done",
          assignee: str | None = "exec", planner: str | None = None,
          updated_at: str = NOW) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, type, status, assignee, planner, "
        "repo, scope_paths_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,NULL,'[]',?,?)",
        (tid, tid, "feature", status, assignee, planner, NOW, updated_at))


def _workflow(conn, wid: str, tid: str, *, status: str = "done") -> None:
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (wid, tid, _json({}), status, NOW, NOW))


def _step(conn, wid: str, sid: str, role: str, *, status: str = "approved",
          run_id: str | None = None, failure_reason: str | None = None) -> None:
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, kind, run_id, failure_reason, updated_at) "
        "VALUES (?,?,?,?,?,0,'task',?,?,?)",
        (wid, sid, sid, role, status, run_id, failure_reason, NOW))


def _run(conn, rid: str, role: str, tid: str, *,
         status: str = "completed",
         failure_class: str | None = None) -> None:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, failure_class, "
        "suspend_kind, started_at, ended_at) VALUES (?,?,?,?,?,NULL,?,?)",
        (rid, role, tid, status, failure_class, NOW, NOW))


def _tokens(conn, rid: str, role: str, tid: str, tokens: int) -> None:
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
        "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
        "VALUES (?,?,?,?,0,0,0,?)", (role, tid, rid, tokens, NOW))


def _seed_scored_and_insufficient(conn) -> None:
    # One executor-scored done task.
    _task(conn, "T-DONE", status="done", assignee="exec",
          updated_at="2026-12-11T00:00:00+00:00")
    _workflow(conn, "W-DONE", "T-DONE")
    _step(conn, "W-DONE", "S1", "exec", run_id="R1")
    _run(conn, "R1", "exec", "T-DONE")
    _tokens(conn, "R1", "exec", "T-DONE", 10)

    # One closed task with no owned steps -> insufficient evidence.
    _task(conn, "T-CLOSED", status="closed", assignee="closer",
          updated_at="2026-12-10T00:00:00+00:00")

    # Non-terminal tasks are never selected.
    _task(conn, "T-TODO", status="todo", assignee="exec",
          updated_at="2026-12-12T00:00:00+00:00")
    conn.commit()


def _seed_infrastructure(conn) -> None:
    _task(conn, "T-INFRA", status="done", assignee="infra",
          updated_at="2026-12-09T00:00:00+00:00")
    _workflow(conn, "W-INFRA", "T-INFRA")
    _step(conn, "W-INFRA", "S1", "infra", status="failed", run_id="R-INFRA")
    _run(conn, "R-INFRA", "infra", "T-INFRA", status="failed",
         failure_class="lease_expired")
    conn.commit()


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", True)


def _connect(tmp_path) -> "object":
    return db.connect(str(tmp_path / "backfill.db"))


def test_report_has_distribution_insufficient_policy_and_roles(tmp_path):
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        out = tmp_path / "reports" / "report.json"

        report = backfill.run_backfill(
            conn, limit=50, output_path=out)

        assert report["window"]["limit"] == 50
        assert report["tasks"]["selected"] == 2
        selected_ids = {item["task_id"] for item in report["tasks_detail"]}
        assert selected_ids == {"T-DONE", "T-CLOSED"}
        assert "T-TODO" not in selected_ids

        # One scored executor + one insufficient closed role.
        assert report["evaluations"]["scored"] == 1
        assert report["evaluations"]["insufficient"] == 1
        assert report["evaluations"]["insufficient_ratio"] == 0.5
        assert report["policy_kind_distribution"] == {"executor": 2}
        assert sum(report["score_distribution"].values()) == 1
        assert report["score_summary"]["n"] == 1
        assert 1.0 <= report["score_summary"]["mean"] <= 5.0

        # Low-confidence is the share of scored rows, not all rows.
        assert report["evaluations"]["low_confidence"] == 1
        assert report["evaluations"]["low_confidence_ratio"] == 1.0
        assert report["exclusion"]["infrastructure"] == 0
        assert report["exclusion"]["harness"] == 0

        assert report["roles"]["exec"]["scored"] == 1
        assert report["roles"]["exec"]["policy_kinds"] == {"executor": 1}
        assert report["roles"]["closer"]["insufficient"] == 1
        assert report["roles"]["closer"]["mean_score"] is None

        assert out.exists()
        disk = json.loads(out.read_text(encoding="utf-8"))
        assert disk["tasks"]["selected"] == 2
        assert disk["evaluations"]["insufficient_ratio"] == 0.5
        assert disk["report_path"] == str(out)
    finally:
        conn.close()


def test_infrastructure_failures_are_reported_as_excluded(tmp_path):
    conn = _connect(tmp_path)
    try:
        _seed_infrastructure(conn)
        report = backfill.run_backfill(
            conn, limit=50, output_path=tmp_path / "report.json")

        assert report["evaluations"]["insufficient"] == 1
        assert report["exclusion"]["infrastructure"] == 1
        assert report["exclusion"]["excluded"] == 1
        assert report["exclusion"]["insufficient_from_exclusion"] == 1
        assert report["roles"]["infra"]["insufficient"] == 1
        assert report["roles"]["infra"]["exclusion"]["infrastructure"] == 1
    finally:
        conn.close()


def test_limit_selects_most_recent_terminal_tasks(tmp_path):
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        report = backfill.run_backfill(
            conn, limit=1, output_path=tmp_path / "report.json")

        assert report["tasks"]["selected"] == 1
        assert report["tasks_detail"][0]["task_id"] == "T-DONE"
    finally:
        conn.close()


def test_since_window_filters_older_terminal_tasks(tmp_path):
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        report = backfill.run_backfill(
            conn, limit=50, since="2026-12-11T00:00:00+00:00",
            output_path=tmp_path / "report.json")

        assert report["window"]["since"] == "2026-12-11T00:00:00+00:00"
        assert [item["task_id"] for item in report["tasks_detail"]] == ["T-DONE"]
    finally:
        conn.close()


def test_second_run_is_idempotent_even_if_task_stamp_changes(tmp_path):
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        first = backfill.run_backfill(
            conn, limit=50, output_path=tmp_path / "first.json")
        rows_before = conn.execute(
            "SELECT COUNT(*) FROM role_evaluations").fetchone()[0]
        keys_before = sorted(
            row[0] for row in conn.execute(
                "SELECT completion_key FROM role_evaluations").fetchall())

        # A non-completion touch must not create a second row: the tool reuses
        # the completion key already persisted for this task.
        conn.execute(
            "UPDATE tasks SET updated_at='2027-01-01T00:00:00+00:00' "
            "WHERE id='T-DONE'")
        conn.commit()

        second = backfill.run_backfill(
            conn, limit=50, output_path=tmp_path / "second.json")

        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluations").fetchone()[0] == rows_before
        assert sorted(
            row[0] for row in conn.execute(
                "SELECT completion_key FROM role_evaluations").fetchall()
        ) == keys_before
        assert second["evaluations"]["created"] == 0
        assert second["evaluations"]["scored"] == first["evaluations"]["scored"]
        assert second["score_distribution"] == first["score_distribution"]
    finally:
        conn.close()


def test_disabled_flag_refuses_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", False)
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        out = tmp_path / "report.json"
        with pytest.raises(backfill.BackfillDisabled):
            backfill.run_backfill(conn, limit=50, output_path=out)
        assert not out.exists()
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluations").fetchone()[0] == 0
    finally:
        conn.close()


def test_force_enable_is_run_scoped_and_restores_global_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", False)
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        report = backfill.run_backfill(
            conn, limit=50, force_enabled=True,
            output_path=tmp_path / "report.json")

        assert report["feature_flag"]["enabled_at_start"] is False
        assert report["feature_flag"]["forced"] is True
        # The override is explicit and audited in the report, not silent.
        assert report["feature_flag"]["override"] == "force-enable"
        assert report["evaluations"]["scored"] == 1
        assert config.ROLE_EVALUATION_ENABLED is False
    finally:
        conn.close()


def test_report_defaults_to_os_temp_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(backfill.tempfile, "gettempdir", lambda: str(tmp_path))
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        report = backfill.run_backfill(conn, limit=50)
        path = pathlib.Path(report["report_path"])
        assert path.parent == tmp_path / "anvil-role-evaluation-backfill"
        assert path.exists()
    finally:
        conn.close()


def test_cli_writes_report_and_returns_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", False)
    db_path = tmp_path / "cli.db"
    conn = db.connect(str(db_path))
    try:
        _seed_scored_and_insufficient(conn)
    finally:
        conn.close()
    out = tmp_path / "cli-report.json"

    code = backfill.main([
        "--db", str(db_path), "--force-enable", "--output", str(out),
        "--limit", "10",
    ])

    assert code == 0
    assert out.exists()
    disk = json.loads(out.read_text(encoding="utf-8"))
    assert disk["evaluations"]["scored"] == 1
    assert "report:" in capsys.readouterr().out


def test_completion_key_uses_terminal_status_and_task_stamp(tmp_path):
    conn = _connect(tmp_path)
    try:
        _seed_scored_and_insufficient(conn)
        report = backfill.run_backfill(
            conn, limit=50, output_path=tmp_path / "report.json")
        by_task = {item["task_id"]: item for item in report["tasks_detail"]}
        assert by_task["T-DONE"]["completion_key"].startswith("done:T-DONE:")
        assert by_task["T-CLOSED"]["completion_key"].startswith("closed:T-CLOSED:")
        assert by_task["T-DONE"]["status"] == "done"
        assert by_task["T-CLOSED"]["status"] == "closed"
    finally:
        conn.close()
