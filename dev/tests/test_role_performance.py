"""Shared role performance ledger (v1.85)."""
from __future__ import annotations

from anvil import db
from anvil.services import role_performance, role_space
from anvil.util import now_iso


def _seed(conn) -> None:
    for tid, status, rejected in (
            ("T-OK", "done", None),
            ("T-BAD", "done", now_iso())):
        conn.execute(
            "INSERT INTO tasks (id, title, status, review_rejected_at, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (tid, tid, status, rejected, now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_at, "
        "updated_at) VALUES (?,?,?,?,?,?)",
        ("W", "T-OK", "{}", "done", now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, updated_at) VALUES (?,?,?,?,?,?,?)",
        ("W", "S1", "a", "perf-role", "approved", 0, now_iso()))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, updated_at) VALUES (?,?,?,?,?,?,?)",
        ("W", "S2", "b", "perf-role", "approved", 1, now_iso()))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, rework_count, updated_at) VALUES (?,?,?,?,?,?,?)",
        ("W", "S3", "c", "perf-role", "failed", 0, now_iso()))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, role_space_version, "
        "started_at, ended_at) VALUES (?,?,?,?,?,?,?)",
        ("R1", "perf-role", "T-OK", "completed", 2, now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, role_space_version, "
        "started_at, ended_at) VALUES (?,?,?,?,?,?,?)",
        ("R2", "perf-role", "T-BAD", "completed", 1, now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
        "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("perf-role", "T-OK", "R1", 10, 5, 0, 0, now_iso()))
    conn.commit()


def test_performance_aggregates_and_filters_by_version(tmp_path):
    conn = db.connect(str(tmp_path / "perf.db"))
    try:
        _seed(conn)
        all_versions = role_performance.performance(conn, "perf-role")
        assert all_versions["runs"] == 2
        assert all_versions["tasks"] == 2
        assert all_versions["success_rate"] == 1.0
        assert all_versions["review_reject_rate"] == 0.5
        assert all_versions["steps"]["total"] == 3
        assert all_versions["steps"]["failed"] == 1
        assert all_versions["steps"]["rework"] == 1
        assert all_versions["first_pass_yield"] == 0.5
        assert all_versions["tokens"] == 15
        v2 = role_performance.performance(conn, "perf-role", version=2)
        assert v2["runs"] == 1
        assert v2["tasks"] == 1
        assert v2["review_reject_rate"] == 0.0
    finally:
        conn.close()


def test_role_space_actual_performance_keeps_legacy_keys(tmp_path):
    conn = db.connect(str(tmp_path / "legacy.db"))
    try:
        _seed(conn)
        perf = role_space.actual_performance(conn, "perf-role", 2)
        assert perf["version"] == 2
        assert perf["tasks"] == 1
        assert perf["rework_steps"] == 1
        assert perf["rework_rate"] == 1.0
    finally:
        conn.close()
