"""v1.71 #185: cross-task lifecycle-lock benchmark smoke test.

The harness must emit the baseline fields the release comparison needs on a
minimal, deterministic run: N unrelated tasks' total completion time, average
and tail tick cost, tasks advanced per tick, plus the exact command and
configuration used.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# dev/tests/test_benchmarks_lock.py -> dev
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.benchmarks import lock_benchmark  # noqa: E402

pytest.importorskip("anvil.graph")


def test_minimal_lock_benchmark_emits_required_fields(tmp_path):
    report = lock_benchmark.run_lock_benchmark(
        tmp_path / "lock-bench.db",
        tasks=3,
        steps_per_task=2,
        tick_interval_ms=0,
        workdir=tmp_path / "work",
        command="python -m scripts.benchmarks.lock_benchmark --tasks 3 "
                "--steps-per-task 2",
    )

    config = report["configuration"]
    assert config["tasks"] == 3
    assert config["steps_per_task"] == 2
    assert config["tick_interval_ms"] == 0
    assert config["agent_calls"] == 0
    assert isinstance(config["seed"], int)
    # 报告必须记录生效的锁作用域，否则 global/task 基线无法区分。
    assert config["lock_scope"] in ("global", "task")
    assert report["command"].startswith("python -m scripts.benchmarks.")

    result = report["result"]
    assert result["completed_tasks"] == 3
    assert result["ticks"] >= 2
    assert result["total_completion_ms"] > 0.0

    # Average and tail tick cost.
    tick_cost = result["tick_cost"]
    for key in ("count", "mean_ms", "p50_ms", "p95_ms", "max_ms"):
        assert key in tick_cost
    assert tick_cost["count"] == result["ticks"]
    assert tick_cost["p95_ms"] >= tick_cost["mean_ms"] >= 0.0
    assert tick_cost["max_ms"] >= tick_cost["p95_ms"]

    # Tasks advanced per tick.
    per_tick = result["tasks_advanced_per_tick"]
    for key in ("mean", "min", "max", "total", "per_tick"):
        assert key in per_tick
    assert len(per_tick["per_tick"]) == result["ticks"]
    assert per_tick["total"] == 3 * 2
    assert per_tick["max"] <= 3
    assert per_tick["mean"] == pytest.approx(per_tick["total"] / result["ticks"])

    # Provenance.
    assert report["meta"]["version"]
    assert report["meta"]["seed_digest"]


def test_lock_benchmark_records_scope_and_option_changes_it(tmp_path):
    """--lock-scope 让 global/task 两种基线都可复现，报告记录生效值。"""
    from anvil import config

    default_scope = config.WORKFLOW_LOCK_SCOPE
    report = lock_benchmark.run_lock_benchmark(
        tmp_path / "default.db", tasks=2, steps_per_task=1,
        workdir=tmp_path / "w-default",
        command="python -m scripts.benchmarks.lock_benchmark --tasks 2")
    assert report["configuration"]["lock_scope"] == default_scope

    for scope in ("global", "task"):
        scoped = lock_benchmark.run_lock_benchmark(
            tmp_path / f"{scope}.db", tasks=2, steps_per_task=1,
            lock_scope=scope, workdir=tmp_path / f"w-{scope}",
            command=f"python -m scripts.benchmarks.lock_benchmark "
                    f"--lock-scope {scope} --tasks 2")
        assert scoped["configuration"]["lock_scope"] == scope


def test_lock_seed_is_deterministic(tmp_path):
    first = lock_benchmark.build_lock_seed_db(
        tmp_path / "a.db", tasks=4, steps_per_task=3)
    second = lock_benchmark.build_lock_seed_db(
        tmp_path / "b.db", tasks=4, steps_per_task=3)

    assert first["digest"] == second["digest"]
    assert first["tasks"] == 4
    assert first["steps"] == 12
