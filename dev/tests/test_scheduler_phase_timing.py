"""调度 tick 的 phase 计时与 >500ms 告警（v1.70 M0 可观测性）。"""
from __future__ import annotations

import logging

import pytest

from anvil import config
from anvil.scheduler import Scheduler

from tests.graph.conftest import make_env

pytest.importorskip("anvil.graph")


def test_tick_records_per_phase_timings(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    sched = Scheduler(env["db_path"], env["orch"])

    sched.tick_once()

    assert "governance.governance" in sched.last_phase_timings_ms
    assert "advance.advance_workflows" in sched.last_phase_timings_ms
    assert "reconcile.reconcile" in sched.last_phase_timings_ms
    assert all(value >= 0.0 for value in sched.last_phase_timings_ms.values())
    assert sched.last_tick_ms >= 0.0


def test_phase_over_threshold_logs_warning(tmp_path, monkeypatch, caplog):
    env = make_env(tmp_path, monkeypatch)
    # 极小正阈值让每个 phase 都必然超限，避免依赖真实耗时抖动。
    monkeypatch.setattr(config, "SCHEDULER_PHASE_WARN_MS", 1e-9)
    sched = Scheduler(env["db_path"], env["orch"])

    with caplog.at_level(logging.WARNING, logger="anvil.scheduler"):
        sched.tick_once()

    warnings = [r.getMessage() for r in caplog.records
                if "scheduler phase" in r.getMessage() and "took" in r.getMessage()]
    assert warnings, [r.getMessage() for r in caplog.records]
    assert any("governance.governance" in message for message in warnings)
