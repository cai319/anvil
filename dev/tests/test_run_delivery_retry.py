"""#444/#457: persisted delivery retry/backoff and stalled-reaper queue safety."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil import config, perf_metrics, shutdown as shutdown_service
from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import daemon as daemon_service
from anvil.services import run_delivery
from anvil.util import now_iso, parse_utc

from tests.graph.conftest import make_env, seed_task_run
from tests.graph.test_run_delivery_flow import _busy_role, _settle, _setup

pytest.importorskip("anvil.graph")


class _Plan:
    executable = "claude"
    args_new: list[str] = []
    args_resume: list[str] = []
    ctx: dict = {}
    cwd = "."
    env: dict = {}
    timeout_seconds = 1.0
    model_pool: list[str] = []
    context_window_floor = None
    runtime_id = "claude-code"
    workspace_path = "."
    sandbox_policy: dict = {}
    prompt = "p"
    wake_note = None
    task_id = None
    slice_key = None
    slice_id = None
    stage = None


@pytest.fixture(autouse=True)
def _cleanup():
    original = daemon_service.get_manager()
    perf_metrics.reset_delivery_queue_stats()
    yield
    try:
        cur = daemon_service.get_manager()
        if cur is not None and cur is not original:
            cur.shutdown()
    except Exception:
        pass
    shutdown_service.reset_shutdown()
    daemon_service.bind_manager(original)
    perf_metrics.reset_delivery_queue_stats()


def _free_role(role) -> None:
    role.busy = False
    role.proc = None
    role.current_run_id = None
    role.current_task_id = None


def test_failed_queued_delivery_schedules_backoff_retry_then_delivers_once(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DELIVERY_RETRY_BACKOFF_SECONDS", 30)
    monkeypatch.setattr(config, "DELIVERY_RETRY_MAX_BACKOFF_SECONDS", 600)
    monkeypatch.setattr(config, "DELIVERY_RETRY_MAX_ATTEMPTS", 3)
    env = make_env(tmp_path, monkeypatch)
    mgr, _counters = _setup(env, monkeypatch)
    role = _busy_role(mgr)
    run = seed_task_run(env, "T-RETRY")
    conn = open_conn(env["db_path"])
    try:
        assert mgr.enqueue_run_delivery(
            conn, run["id"], priority=20)["queued"] is True
        calls = {"resolve": 0}
        delivered: list[str] = []

        def resolve(conn_, run_id):
            calls["resolve"] += 1
            if calls["resolve"] == 1:
                raise RuntimeError("render exploded")
            return _Plan()

        mgr.on_resolve_delivery = resolve
        mgr.on_project = lambda *a, **k: None
        monkeypatch.setattr(
            mgr, "_switch_context_locked",
            lambda conn_, role_, item: delivered.append(item.run_id) or True)
        _free_role(role)

        before = datetime.now(timezone.utc)
        mgr.reconcile_persisted_deliveries(conn)
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "queued"
        assert row["attempts"] == 1
        assert row["dropped_reason"] == "spawn_error"
        next_at = parse_utc(row["next_delivery_at"])
        assert next_at is not None
        assert next_at >= before + timedelta(seconds=29)
        assert next_at <= before + timedelta(seconds=40)
        assert delivered == []
        assert calls["resolve"] == 1
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run["id"],)
        ).fetchone()[0] == "projecting"

        audit = conn.execute(
            "SELECT payload_json FROM audit WHERE action='queue.delivery_retry' "
            "ORDER BY id DESC LIMIT 1").fetchone()
        payload = json.loads(audit["payload_json"])
        assert payload["run_id"] == run["id"]
        assert payload["reason"] == "spawn_error"
        assert payload["attempt"] == 1
        assert payload["next_attempt"] == 2
        assert payload["next_delivery_at"] == row["next_delivery_at"]

        dq = perf_metrics.snapshot()["delivery_queue"]
        assert dq["attempts_total"] == 1
        assert dq["retries_total"] == 1
        assert dq["retries_by_role"] == {"dev": 1}
        assert dq["last_retry"]["run_id"] == run["id"]
        assert dq["last_retry"]["attempt"] == 2
        assert dq["last_retry"]["reason"] == "spawn_error"

        # Not due yet: reconciliation leaves the row queued without resolving.
        mgr.reconcile_persisted_deliveries(conn)
        assert delivered == []
        assert calls["resolve"] == 1

        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        conn.execute(
            "UPDATE run_deliveries SET next_delivery_at=?, enqueued_at=? "
            "WHERE run_id=? AND status='queued'",
            (past, past, run["id"]))
        conn.commit()
        mgr.reconcile_persisted_deliveries(conn)
        assert delivered == [run["id"]]
        assert calls["resolve"] == 2
        done = run_delivery.get(conn, run["id"])
        assert done["status"] == "delivered"
        assert done["attempts"] == 2
        assert done["delivered_at"] is not None

        dq = perf_metrics.snapshot()["delivery_queue"]
        assert dq["attempts_total"] == 2
        assert dq["retries_total"] == 1
        assert dq["last_retry"]["attempt"] == 2
        assert dq["last_retry"]["reason"] == "spawn_error"

        # No duplicate delivery after the retry succeeds.
        mgr.reconcile_persisted_deliveries(conn)
        assert delivered == [run["id"]]
        assert calls["resolve"] == 2
    finally:
        conn.close()


def test_send_failure_retries_with_backoff_then_fails_when_exhausted(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DELIVERY_RETRY_BACKOFF_SECONDS", 20)
    monkeypatch.setattr(config, "DELIVERY_RETRY_MAX_ATTEMPTS", 2)
    env = make_env(tmp_path, monkeypatch)
    mgr, _counters = _setup(env, monkeypatch)
    role = _busy_role(mgr)
    run = seed_task_run(env, "T-SEND-RETRY")
    conn = open_conn(env["db_path"])
    try:
        assert mgr.enqueue_run_delivery(conn, run["id"], priority=20)["queued"]
        mgr.on_resolve_delivery = lambda _conn, _rid: _Plan()
        mgr.on_project = lambda *a, **k: None
        attempts: list[str] = []

        def fail_send(conn_, role_, item):
            attempts.append(item.run_id)
            raise RuntimeError("stdin closed")

        monkeypatch.setattr(mgr, "_switch_context_locked", fail_send)
        _free_role(role)

        mgr.reconcile_persisted_deliveries(conn)
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "queued"
        assert row["attempts"] == 1
        assert row["dropped_reason"] == "delivery_error"
        assert row["next_delivery_at"] is not None
        assert conn.execute(
            "SELECT status FROM runs WHERE id=?", (run["id"],)
        ).fetchone()[0] == "projecting"
        assert len(attempts) == 1

        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        conn.execute(
            "UPDATE run_deliveries SET next_delivery_at=?, enqueued_at=? "
            "WHERE run_id=? AND status='queued'",
            (past, past, run["id"]))
        conn.commit()
        mgr.reconcile_persisted_deliveries(conn)

        # Second attempt exhausts the 2-attempt budget: final failure is
        # visible on both the run and the queue row.
        final = run_delivery.get(conn, run["id"])
        assert final["status"] == "dropped"
        assert final["attempts"] == 2
        assert final["dropped_reason"] == "delivery_error"
        run_row = conn.execute(
            "SELECT status, failure_class FROM runs WHERE id=?",
            (run["id"],)).fetchone()
        assert tuple(run_row) == ("failed", "delivery_error")
        assert len(attempts) == 2
        dq = perf_metrics.snapshot()["delivery_queue"]
        assert dq["attempts_total"] == 2
        assert dq["retries_total"] == 1
        assert dq["last_retry"]["attempt"] == 2
        assert dq["last_retry"]["reason"] == "delivery_error"
    finally:
        conn.close()


def test_suspended_run_with_existing_native_session_queued_behind_busy_role_remains_queued_until_delivered_once(
        tmp_path, monkeypatch):
    """Critical #457 regression: stalled reaper must not promote/drop queued runs."""
    env = make_env(tmp_path, monkeypatch)
    mgr, counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-QUEUED-NATIVE")
    conn = open_conn(env["db_path"])
    try:
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='system_restart', "
            "native_session_id='rs:dev', started_at='2020-01-01T00:00:00+00:00' "
            "WHERE id=?", (run["id"],))
        conn.commit()
        role = _busy_role(mgr)
        # Re-woken suspended run is persisted queued behind the busy role and
        # sits in the projecting phase with its previous native session id.
        conn.execute(
            "UPDATE runs SET status='projecting' WHERE id=?", (run["id"],))
        conn.commit()
        assert mgr.enqueue_run_delivery(
            conn, run["id"], priority=20)["queued"] is True

        sched = Scheduler(env["db_path"], env["orch"], daemon=mgr)
        for _ in range(3):
            sched.tick_once()
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "queued"
        assert row["attempts"] == 0
        current = conn.execute(
            "SELECT status, native_session_id FROM runs WHERE id=?",
            (run["id"],)).fetchone()
        assert tuple(current) == ("projecting", "rs:dev")
        assert counters["resolve"] == []
        assert counters["prompt"] == []
        assert counters["materialize"] == []
        assert counters["spawn"] == []

        # Once the role frees up, the queue delivers exactly once.
        _free_role(role)
        sched.tick_once()
        assert counters["resolve"] == [run["id"]]
        assert len(counters["spawn"]) == 1
        delivered = run_delivery.get(conn, run["id"])
        assert delivered["status"] == "delivered"
        assert delivered["attempts"] == 1
        final = conn.execute(
            "SELECT status, native_session_id FROM runs WHERE id=?",
            (run["id"],)).fetchone()
        assert final["status"] == "running"
        assert final["native_session_id"] == "rs:dev"

        # Further ticks/restarts do not re-deliver.
        sched.tick_once()
        assert len(counters["spawn"]) == 1
    finally:
        conn.close()


def test_dangling_skill_links_deliver_on_first_attempt(tmp_path, monkeypatch):
    from anvil import diagnostics
    from anvil.services import role_space

    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)
    env = make_env(tmp_path, monkeypatch)
    mgr, calls = _setup(env, monkeypatch)
    role = _busy_role(mgr)
    run = seed_task_run(env, "T-SKILLS")
    skills = role_space.role_home("dev") / ".claude" / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    catalog = tmp_path / "private-catalog"
    valid = catalog / "architecture-diagram"
    valid.mkdir(parents=True)
    (valid / "SKILL.md").write_text("usable", encoding="utf-8")
    missing = {"grill-me", "to-spec", "to-tickets"}
    try:
        for name in missing | {valid.name}:
            (skills / name).symlink_to(catalog / name, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("symlink privilege unavailable")
        raise

    monkeypatch.setattr(config, "LOG_LEVEL", "WARNING")
    conn = open_conn(env["db_path"])
    try:
        assert mgr.enqueue_run_delivery(conn, run["id"], priority=20)["queued"]
        _free_role(role)
        mgr.reconcile_persisted_deliveries(conn)
        _settle(role)
        row = run_delivery.get(conn, run["id"])
        assert (row["status"], row["attempts"]) == ("delivered", 1)
        assert len(calls["spawn"]) == 1
        home = role_space.run_home_for_row(conn, run)
        staged = home / ".claude" / "skills"
        assert {p.name for p in staged.iterdir()} == {valid.name}
        assert not (staged / valid.name).is_symlink()
        assert (staged / valid.name / "SKILL.md").read_text() == "usable"
        assert all((skills / name).is_symlink() for name in missing)
        items = diagnostics.snapshot("WARNING", "runtime", run["id"], 20)["items"]
        skipped = [item for item in items if item["event"] == "skill_link_skipped"]
        assert len(skipped) == len(missing)
        assert {item["context"]["role"] for item in skipped} == {"dev"}
        assert "private-catalog" not in json.dumps(skipped)
    finally:
        conn.close()
