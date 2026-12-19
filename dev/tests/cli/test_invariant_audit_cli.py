"""#468: read-only execution invariant audit CLI."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from typer.testing import CliRunner

from anvil import db
from anvil_cli.main import app

runner = CliRunner()
NOW = "2026-01-01T00:00:00+00:00"


def _connect(tmp_path: Path):
    path = tmp_path / "anvil.db"
    conn = db.connect(str(path))
    return path, conn


def _seed(conn, *, violation: bool = False) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        ("T1", "invariant task", "in_progress", "[]", "[]", NOW, NOW))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?)",
        ("W1", "T1", "{}", "running", NOW, NOW))
    conn.execute(
        "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
        "slice_kind, title, role_slug, depends_on_json, status, created_at, "
        "updated_at) VALUES ('wfs-1','W1','S1','S1','flat','slice','dev',"
        "'[]',?,?,?)",
        ("failed" if violation else "approved", NOW, NOW))
    conn.execute(
        "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
        "slice_kind, title, role_slug, depends_on_json, status, created_at, "
        "updated_at) VALUES ('wfs-2','W1','S2','S2','flat','slice','dev',"
        "'[\"S1\"]','pending',?,?)", (NOW, NOW))
    if violation:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
            "status, run_kind, started_at) VALUES "
            "('R1','dev','T1','W1','S1','running','work',?)", (NOW,))
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, workflow_id, step_id, "
            "status, run_kind, started_at) VALUES "
            "('R2','dev','T1','W1','S1','running','work',?)", (NOW,))
    conn.commit()


def _invoke(path: Path, *args: str):
    return runner.invoke(app, ["invariants", "--db", str(path), *args])


def test_clean_audit_json_exits_zero_and_is_read_only(tmp_path):
    path, conn = _connect(tmp_path)
    _seed(conn, violation=False)
    conn.close()
    digest_before = hashlib.sha256(path.read_bytes()).hexdigest()

    result = _invoke(path, "--json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["command"] == "invariants"
    assert payload["mode"] == "read-only"
    assert payload["db"] == str(path)
    assert payload["ok"] is True
    assert payload["violations"] == []
    assert payload["total"] == 0
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest_before


def test_violations_exit_conflict_and_report_object_reason(tmp_path):
    path, conn = _connect(tmp_path)
    _seed(conn, violation=True)
    conn.close()

    result = _invoke(path, "--json")

    assert result.exit_code == 3, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["total"] >= 2
    closure = next(
        v for v in payload["violations"]
        if v["invariant"] == "failed_closure_pending")
    assert closure["object_type"] == "slice"
    assert closure["object_id"] == "S2"
    assert closure["reason"].endswith("S1")
    assert closure["workflow_id"] == "W1"
    assert payload["counts"]["failed_closure_pending"] == 1


def test_human_output_lists_violations(tmp_path):
    path, conn = _connect(tmp_path)
    _seed(conn, violation=True)
    conn.close()

    result = _invoke(path)

    assert result.exit_code == 3, result.output
    assert "invariants:" in result.stdout
    assert "failed_closure_pending" in result.stdout
    assert "slice:S2" in result.stdout
    assert "S1" in result.stdout
    assert "database:" in result.stdout


def test_filters_narrow_audit_scope(tmp_path):
    path, conn = _connect(tmp_path)
    _seed(conn, violation=True)
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES ('T2','other','in_progress',?,?)", (NOW, NOW))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W2','T2','{}','running',?,?)",
        (NOW, NOW))
    conn.execute(
        "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
        "slice_kind, title, role_slug, status, created_at, updated_at) "
        "VALUES ('wfs-3','W2','S9','S9','flat','slice','dev','approved',?,?)",
        (NOW, NOW))
    conn.commit()
    conn.close()

    clean = _invoke(path, "--task-id", "T2", "--json")
    assert clean.exit_code == 0, clean.output
    assert json.loads(clean.stdout)["ok"] is True

    scoped = _invoke(path, "--workflow-id", "W1", "--json")
    assert scoped.exit_code == 3, scoped.output
    payload = json.loads(scoped.stdout)
    assert payload["filters"] == {"workflow_id": "W1", "task_id": None}
    assert {v["workflow_id"] for v in payload["violations"]} == {"W1"}


def test_missing_database_is_usage_error(tmp_path):
    missing = tmp_path / "missing.db"

    result = _invoke(missing, "--json")

    assert result.exit_code == 2, result.output
    assert "数据库不存在" in result.output
    assert not missing.exists()


def test_legacy_schema_database_is_rejected(tmp_path):
    path, conn = _connect(tmp_path)
    _seed(conn, violation=True)
    conn.execute(
        "UPDATE settings SET value='4' WHERE key='schema.version'")
    conn.commit()
    conn.close()

    result = _invoke(path, "--json")

    assert result.exit_code == 2, result.output
    assert "schema" in result.output
