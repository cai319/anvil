"""A stuck background phase must be visible while no tick can finish."""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from anvil import config, diagnostics, perf_metrics, scheduler, scheduler_watchdog, shutdown
from anvil.api import events
from tests.graph.conftest import make_env


@pytest.fixture(autouse=True)
def clean_state():
    shutdown.reset_shutdown()
    perf_metrics.reset_scheduler_stats()
    yield
    shutdown.reset_shutdown()
    perf_metrics.reset_scheduler_stats()


def test_stuck_phase_reported_once_until_scheduler_resumes(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "BACKUP_ENABLED", False)
    monkeypatch.setattr(scheduler_watchdog, "POLL_SECONDS", 0.01)
    sched = scheduler.Scheduler(env["db_path"], env["orch"], interval=120)
    entered, release = threading.Event(), threading.Event()
    stalled, recovered = threading.Event(), threading.Event()
    records = []

    def phase():
        if threading.current_thread() is sched._thread:
            entered.set()
            release.wait(5)

    def record(level, source, event, **context):
        if event in ("scheduler_stalled", "scheduler_recovered"):
            records.append((level, event, context))
            (stalled if event == "scheduler_stalled" else recovered).set()

    monkeypatch.setattr(diagnostics, "record", record)
    sched._phase_domains = lambda conn: (("recovery", (("pump_created", phase),)),)
    sched.start()
    try:
        assert entered.wait(2)
        monkeypatch.setattr(scheduler_watchdog, "STALL_SECONDS", 0.1)
        assert stalled.wait(2)
        # A successful manual control tick cannot hide a frozen background loop.
        sched.tick_once()
        assert not recovered.wait(0.15)
        state = perf_metrics.scheduler_stats()
        assert state["running"] and state["stalled_phase"] == "recovery.pump_created"
        assert state["stall_seconds"] >= 0.1
        assert len(records) == 1
        release.set()
        assert recovered.wait(2)
        # The scheduler is intentionally asleep for 120s between ticks.
        assert not sched._stop.wait(0.15)
        assert perf_metrics.scheduler_stats()["stalled_phase"] is None
        assert [(level, event) for level, event, _ in records] == [
            ("ERROR", "scheduler_stalled"), ("WARNING", "scheduler_recovered")]
        assert all(c["phase"] == "recovery.pump_created" and c["duration_ms"] >= 100
                   for _, _, c in records)
    finally:
        release.set()
        sched.stop()
    assert not sched._watchdog.is_alive()
    assert not sched._thread.is_alive()


async def test_scheduler_health_survives_reconnect_and_tick_coalescing():
    perf_metrics.note_scheduler_state(running=True)
    sub = events.subscribe(maxsize=1)
    try:
        events.publish("tick", {})
        await asyncio.sleep(0)
        perf_metrics.note_scheduler_stall(("advance.advance_workflows", time.monotonic()))
        events.publish("tick", {})
        await asyncio.sleep(0)
        handshake = json.loads(events._event_json("connected"))
        assert handshake["payload"]["stalled_phase"] == "advance.advance_workflows"
        assert json.loads(await sub.get(1))["payload"] == handshake["payload"]
        assert not sub.get_nowait()
        events.publish("tick", {})
        await asyncio.sleep(0)
        perf_metrics.note_scheduler_stall(None)
        events.publish("tick", {})
        await asyncio.sleep(0)
        assert "stalled_phase" not in json.loads(await sub.get(1))["payload"]
        assert perf_metrics.scheduler_stats()["stall_seconds"] == 0
    finally:
        sub.close()


def test_shutdown_during_stall_clears_health_without_fake_recovery(monkeypatch):
    monkeypatch.setattr(scheduler_watchdog, "POLL_SECONDS", 0.005)
    monkeypatch.setattr(scheduler_watchdog, "STALL_SECONDS", 0.01)
    records = []
    blocked = threading.Event()
    published = threading.Event()
    sched = scheduler.Scheduler(":memory:", None)
    monkeypatch.setattr(sched, "tick_once", lambda: blocked.wait(5))
    monkeypatch.setattr(scheduler, "publish", lambda *_: published.set())
    monkeypatch.setattr(diagnostics, "record",
                        lambda level, source, event, **kw: records.append(event))
    sched.start()
    try:
        assert published.wait(2)
        assert perf_metrics.scheduler_stalled_phase() == "tick.open"
        sched.begin_shutdown()
        assert perf_metrics.scheduler_stalled_phase() is None
    finally:
        blocked.set()
        sched.stop()
    assert records == ["scheduler_stalled"]
    assert not sched._watchdog.is_alive()
