"""v1.70 基准设施：种子库必须确定性生成 200 runs / 1k steps。"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

# dev/tests/test_benchmarks_seed.py -> dev
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmarks import seed as seed_mod  # noqa: E402


def _counts(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(db_path)
    try:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("tasks", "workflows", "workflow_steps", "runs")
        }
    finally:
        conn.close()


def test_seed_builds_default_200_runs_and_1000_steps(tmp_path):
    manifest = seed_mod.build_seed_db(tmp_path / "seed.db")

    assert manifest["runs"] == 200
    assert manifest["steps"] == 1000
    assert manifest["seed"] == 135
    assert _counts(tmp_path / "seed.db") == {
        "tasks": 200,
        "workflows": 200,
        "workflow_steps": 1000,
        "runs": 200,
    }
    assert manifest["digest"] == seed_mod.content_digest(tmp_path / "seed.db")


def test_seed_is_deterministic_across_builds(tmp_path):
    first = seed_mod.build_seed_db(tmp_path / "a.db")
    second = seed_mod.build_seed_db(tmp_path / "b.db")

    assert first["digest"] == second["digest"]
    assert seed_mod.table_counts(tmp_path / "a.db") == seed_mod.table_counts(
        tmp_path / "b.db")


def test_seed_honours_custom_counts(tmp_path):
    manifest = seed_mod.build_seed_db(tmp_path / "small.db", runs=7, steps=23)

    assert manifest["runs"] == 7
    assert manifest["steps"] == 23
    counts = _counts(tmp_path / "small.db")
    assert counts["tasks"] == 7
    assert counts["workflows"] == 7
    assert counts["runs"] == 7
    assert counts["workflow_steps"] == 23


def test_seed_refuses_to_overwrite_without_force(tmp_path):
    path = tmp_path / "seed.db"
    seed_mod.build_seed_db(path)

    with pytest.raises(FileExistsError):
        seed_mod.build_seed_db(path)

    again = seed_mod.build_seed_db(path, force=True)
    assert again["runs"] == 200
