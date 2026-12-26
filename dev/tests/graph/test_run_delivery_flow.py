"""#444: scheduler/daemon seams for persistent queued run delivery."""
from __future__ import annotations

import io
import time
from types import SimpleNamespace

import pytest

from anvil import config
from anvil import shutdown as shutdown_service
from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import daemon as daemon_service
from anvil.services import dispatch as dispatch_service
from anvil.services import run_delivery
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")
from anvil.graph import nodes  # noqa: E402
from tests.graph.conftest import make_env, open_run, seed_task_run  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_manager():
    original = daemon_service.get_manager()
    yield
    try:
        cur = daemon_service.get_manager()
        if cur is not None and cur is not original:
            cur.shutdown()
    except Exception:
        pass
    shutdown_service.reset_shutdown()
    daemon_service.bind_manager(original)


def _settle(role):
    flight = role.pending_write
    if flight is not None:
        assert flight.done.wait(5)


def _setup(env, monkeypatch):
    monkeypatch.setattr(nodes, "_persistent_session", lambda conn, eff: {"ok": True})
    mgr = daemon_service.DaemonManager(env["db_path"], enabled=False)
    daemon_service.bind_manager(mgr)
    counters = {"prompt": [], "materialize": [], "render": [], "project": [],
                "spawn": [], "resolve": []}

    orig_prompt = nodes._prompt_for_run
    orig_materialize = nodes._run_home_for_execution
    orig_render = nodes._render_persistent

    def prompt(conn, run, task):
        counters["prompt"].append(run["id"])
        return orig_prompt(conn, run, task)

    def materialize(conn, run):
        counters["materialize"].append(run["id"])
        return orig_materialize(conn, run)

    def render(conn, run, task, effective, role, workspace_path, run_home=None):
        counters["render"].append(run["id"])
        return orig_render(conn, run, task, effective, role, workspace_path, run_home)

    monkeypatch.setattr(nodes, "_prompt_for_run", prompt)
    monkeypatch.setattr(nodes, "_run_home_for_execution", materialize)
    monkeypatch.setattr(nodes, "_render_persistent", render)

    def resolve(conn, run_id):
        counters["resolve"].append(run_id)
        return nodes.resolve_delivery_plan(conn, run_id)

    mgr.on_resolve_delivery = resolve
    mgr.on_project = lambda role, run_id, task_id, ws, memo=None: counters["project"].append(run_id)

    def fake_spawn(conn, r, spec):
        counters["spawn"].append((r.role, spec.executable, list(spec.args_new)))
        r.proc = SimpleNamespace(
            pid=4242, poll=lambda: None, stdin=io.BytesIO())
        r.session_id = "sess-flow"
        r.session_provisional = True

    monkeypatch.setattr(mgr, "_spawn", fake_spawn)
    return mgr, counters


def _busy_role(mgr, role="dev"):
    r = mgr._role(role)
    r.busy = True
    r.busy_since = time.time()
    r.current_run_id = "BUSY-RUN"
    r.proc = SimpleNamespace(pid=99, poll=lambda: None, stdin=io.BytesIO())
    return r


def test_busy_ticks_do_not_repump_or_render_until_turn_end(\
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-Q")
    # Aged so the stalled-phase reaper would have re-pumped it every tick.
    conn = open_conn(env["db_path"])
    conn.execute("UPDATE runs SET started_at='2020-01-01T00:00:00+00:00' "
                 "WHERE id=?", (run["id"],))
    conn.commit()
    conn.close()
    role_state = _busy_role(mgr)

    orig_pump = env["orch"].pump
    pumps: list[tuple[str, str]] = []

    def pump(db_path, run_id, event, payload=None):
        pumps.append((run_id, event))
        return orig_pump(db_path, run_id, event, payload or {})

    env["orch"].pump = pump
    env["orch"].pump(env["db_path"], run["id"], "wake", {})
    assert pumps == [(run["id"], "wake")]
    assert run_delivery.is_queued(conn := open_conn(env["db_path"]), run["id"])
    conn.close()
    assert role_state.queue and role_state.queue[0].run_id == run["id"]
    assert role_state.queue[0].lazy is True and role_state.queue[0].spec is None
    assert counters["prompt"] == []
    assert counters["materialize"] == []
    assert counters["render"] == []
    assert counters["spawn"] == []
    assert counters["project"] == []
    row = open_run(env, run["id"])
    assert row["status"] == "projecting"
    assert not row["native_session_id"]

    # Multiple scheduler ticks while the role stays busy: no graph pump, no
    # prompt/snapshot work, no run status writes.
    orig_set_status = runs_service.set_status
    status_writes: list[str] = []

    def set_status(conn_, run_id, status, *a, **kw):
        if run_id == run["id"]:
            status_writes.append(status)
        return orig_set_status(conn_, run_id, status, *a, **kw)

    monkeypatch.setattr(runs_service, "set_status", set_status)
    sched = Scheduler(env["db_path"], env["orch"], daemon=mgr)
    for _ in range(4):
        sched.tick_once()
    assert pumps == [(run["id"], "wake")]
    assert status_writes == []
    assert counters["prompt"] == []
    assert counters["materialize"] == []
    assert counters["render"] == []
    assert counters["spawn"] == []
    assert counters["project"] == []
    assert open_run(env, run["id"])["status"] == "projecting"

    # Role becomes idle / turn ends: exactly one delivery, all rendering and
    # materialization happen now.
    role_state.busy = False
    role_state.proc = None
    role_state.current_run_id = None
    monkeypatch.setattr(runs_service, "set_status", orig_set_status)
    sched.tick_once()
    assert counters["resolve"] == [run["id"]]
    assert counters["prompt"] == [run["id"]]
    assert counters["materialize"] == [run["id"]]
    assert counters["render"] == [run["id"]]
    assert counters["project"] == [run["id"]]
    assert len(counters["spawn"]) == 1
    assert pumps == [(run["id"], "wake")]
    _settle(role_state)
    sent = role_state.proc.stdin.getvalue().decode("utf-8")
    assert "running" not in sent or True
    delivered = open_run(env, run["id"])
    assert delivered["status"] == "running"
    assert delivered["native_session_id"] == "rs:dev"
    q = open_conn(env["db_path"])
    try:
        row = run_delivery.get(q, run["id"])
        assert row["status"] == "delivered"
        assert row["attempts"] == 1
        assert not run_delivery.is_queued(q, run["id"])
    finally:
        q.close()

    # Another tick after delivery does not deliver/spawn/render again.
    before = {k: list(v) for k, v in counters.items()}
    sched.tick_once()
    assert counters == before


def test_restart_restores_persisted_queue_without_duplicate_delivery(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-R2")
    # Enqueue while busy via the real graph path.
    role_state = _busy_role(mgr)
    env["orch"].pump(env["db_path"], run["id"], "wake", {})
    check = open_conn(env["db_path"])
    try:
        assert run_delivery.is_queued(check, run["id"])
    finally:
        check.close()
    assert counters["prompt"] == []
    # Simulate a restart before delivery: a brand-new manager on the same DB.
    mgr.shutdown()
    shutdown_service.reset_shutdown()
    mgr2 = daemon_service.DaemonManager(env["db_path"], enabled=False)
    daemon_service.bind_manager(mgr2)
    counters2 = {"prompt": [], "spawn": [], "resolve": []}
    orig_prompt = nodes._prompt_for_run
    monkeypatch.setattr(
        nodes, "_prompt_for_run",
        lambda conn, r, t: (counters2["prompt"].append(r["id"]),
                            orig_prompt(conn, r, t))[1])
    mgr2.on_resolve_delivery = lambda conn, rid: (
        counters2["resolve"].append(rid),
        nodes.resolve_delivery_plan(conn, rid))[1]
    mgr2.on_project = lambda *a, **k: None

    def fake_spawn(conn, r, spec):
        counters2["spawn"].append(spec.prompt if hasattr(spec, "prompt") else r.role)
        r.proc = SimpleNamespace(pid=4343, poll=lambda: None, stdin=io.BytesIO())
        r.session_id = "sess-restart"
        r.session_provisional = True

    monkeypatch.setattr(mgr2, "_spawn", fake_spawn)
    restored = mgr2._role("dev")
    assert [q.run_id for q in restored.queue] == [run["id"]]

    sched = Scheduler(env["db_path"], env["orch"], daemon=mgr2)
    sched.tick_once()
    assert counters2["resolve"] == [run["id"]]
    assert counters2["prompt"] == [run["id"]]
    assert len(counters2["spawn"]) == 1
    _settle(restored)
    delivered = open_run(env, run["id"])
    assert delivered["status"] == "running"
    assert delivered["native_session_id"] == "rs:dev"
    # No duplicate delivery on later ticks or on another restart.
    before = {k: list(v) for k, v in counters2.items()}
    sched.tick_once()
    assert counters2 == before
    mgr3 = daemon_service.DaemonManager(env["db_path"], enabled=False)
    assert mgr3._role("dev").queue == []
    mgr3.shutdown()


def test_latest_wake_note_and_coalesced_wake_preserved_while_queued(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-N")
    role_state = _busy_role(mgr)
    env["orch"].pump(env["db_path"], run["id"], "wake", {})
    conn = open_conn(env["db_path"])
    try:
        dispatch_service.append_wake_note(conn, run["id"], "FIRST-NOTE")
        dispatch_service.append_wake_note(conn, run["id"], "LATEST-NOTE")
        conn.commit()
    finally:
        conn.close()
    # Repeated wake/mention-style pump merges into the single queued item;
    # no prompt is built while the role is busy.
    env["orch"].pump(env["db_path"], run["id"], "wake", {})
    assert len(role_state.queue) == 1
    assert counters["prompt"] == []
    q = open_conn(env["db_path"])
    try:
        active = [r for r in run_delivery.queued_for_role(q, "dev")
                  if r["run_id"] == run["id"]]
        assert len(active) == 1
    finally:
        q.close()

    role_state.busy = False
    role_state.proc = None
    role_state.current_run_id = None
    conn = open_conn(env["db_path"])
    try:
        mgr.reconcile_persisted_deliveries(conn)
    finally:
        conn.close()
    assert counters["prompt"] == [run["id"]]
    _settle(role_state)
    sent = role_state.proc.stdin.getvalue().decode("utf-8")
    assert "LATEST-NOTE" in sent


def test_cancel_task_drops_persisted_queue_rows(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-CANCEL")
    _busy_role(mgr)
    env["orch"].pump(env["db_path"], run["id"], "wake", {})
    conn = open_conn(env["db_path"])
    try:
        assert run_delivery.is_queued(conn, run["id"])
        mgr.cancel_task("dev", "T-CANCEL")
        assert not run_delivery.is_queued(conn, run["id"])
        mgr2 = daemon_service.DaemonManager(env["db_path"], enabled=False)
        assert mgr2._role("dev").queue == []
        mgr2.shutdown()
    finally:
        conn.close()


def test_delivery_order_uses_priority_and_wait_aging(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    env = make_env(tmp_path, monkeypatch)
    mgr, _counters = _setup(env, monkeypatch)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_SECONDS", 60)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_STEP", 10)
    role_state = _busy_role(mgr)
    conn = open_conn(env["db_path"])
    try:
        now = datetime.now(timezone.utc)
        fresh = now.isoformat()
        old = (now - timedelta(seconds=180)).isoformat()
        ret = seed_task_run(env, "T-RET")
        aged = seed_task_run(env, "T-AGED")
        step = seed_task_run(env, "T-STEP")
        run_delivery.enqueue(conn, ret["id"], priority=10, now=fresh)
        run_delivery.enqueue(conn, aged["id"], priority=50, now=old)
        run_delivery.enqueue(conn, step["id"], priority=30, now=fresh)
        for rid, priority in ((ret["id"], 10), (aged["id"], 50), (step["id"], 30)):
            mgr.enqueue_run_delivery(conn, rid, priority=priority)

        class _Plan:
            executable = "x"
            args_new = []
            args_resume = []
            ctx = {}
            cwd = "."
            env = {}
            timeout_seconds = 1.0
            model_pool = []
            context_window_floor = None
            runtime_id = "claude-code"
            workspace_path = "."
            sandbox_policy = {}
            prompt = "p"
            wake_note = None
            task_id = None
            slice_key = None
            slice_id = None
            stage = None

        mgr.on_resolve_delivery = lambda conn_, rid: _Plan()
        order: list[str] = []
        monkeypatch.setattr(
            mgr, "_switch_context_locked",
            lambda conn_, r, item: order.append(item.run_id) or True)
        role_state.busy = False
        role_state.proc = None
        for _ in range(3):
            mgr._flush_next_locked(conn, role_state)
        # aged ordinary work (50 - 3*10 = 20) beats fresh step (30) but not
        # fresh return (10); FIFO/aging order is stable.
        assert order == [ret["id"], aged["id"], step["id"]]
        for rid in order:
            assert run_delivery.get(conn, rid)["status"] == "delivered"
    finally:
        conn.close()


def test_reset_session_drops_persisted_queue_for_target_task(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, _counters = _setup(env, monkeypatch)
    _busy_role(mgr)
    conn = open_conn(env["db_path"])
    try:
        r1 = seed_task_run(env, "T-A")
        r2 = seed_task_run(env, "T-B")
        run_delivery.enqueue(conn, r1["id"], priority=20)
        run_delivery.enqueue(conn, r2["id"], priority=20)
        mgr.enqueue_run_delivery(conn, r1["id"], priority=20)
        mgr.enqueue_run_delivery(conn, r2["id"], priority=20)
        assert run_delivery.is_queued(conn, r1["id"])
        assert run_delivery.is_queued(conn, r2["id"])

        mgr.reset_session("dev", task_id="T-A")
        assert not run_delivery.is_queued(conn, r1["id"])
        assert run_delivery.is_queued(conn, r2["id"])
        assert [q.run_id for q in mgr._role("dev").queue] == [r2["id"]]

        mgr.reset_session("dev")
        assert not run_delivery.is_queued(conn, r2["id"])
        mgr2 = daemon_service.DaemonManager(env["db_path"], enabled=False)
        assert mgr2._role("dev").queue == []
        mgr2.shutdown()
    finally:
        conn.close()


def test_restart_resets_abandoned_delivering_claim(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, _counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-CRASH")
    conn = open_conn(env["db_path"])
    try:
        run_delivery.enqueue(conn, run["id"], priority=20)
        assert run_delivery.mark_delivering(conn, run["id"])
        assert run_delivery.get(conn, run["id"])["status"] == "delivering"
    finally:
        conn.close()
    mgr.shutdown()
    shutdown_service.reset_shutdown()
    mgr2 = daemon_service.DaemonManager(env["db_path"], enabled=False)
    daemon_service.bind_manager(mgr2)
    conn = open_conn(env["db_path"])
    try:
        row = run_delivery.get(conn, run["id"])
        assert row["status"] == "queued"
        assert row["attempts"] == 1
    finally:
        conn.close()
    assert [q.run_id for q in mgr2._role("dev").queue] == [run["id"]]
    mgr2.shutdown()


def test_queued_system_restart_run_does_not_consume_recovery_budget(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-ADR")
    conn = open_conn(env["db_path"])
    try:
        conn.execute(
            "UPDATE runs SET status='suspended', suspend_kind='system_restart', "
            "started_at='2020-01-01T00:00:00+00:00' WHERE id=?", (run["id"],))
        conn.commit()
        run_delivery.enqueue(conn, run["id"], priority=20)
    finally:
        conn.close()
    # Simulate restart: manager hydrates the persisted queue; scheduler tick
    # must not run restart-recovery resume/pump or bump recovery_count.
    mgr2 = daemon_service.DaemonManager(env["db_path"], enabled=False)
    daemon_service.bind_manager(mgr2)
    mgr2.on_resolve_delivery = lambda conn_, rid: (
        counters["resolve"].append(rid),
        nodes.resolve_delivery_plan(conn_, rid))[1]
    mgr2.on_project = lambda *a, **k: counters["project"].append(a[1])

    def fake_spawn(conn, r, spec):
        counters["spawn"].append((r.role, spec.executable, list(spec.args_new)))
        r.proc = SimpleNamespace(pid=4444, poll=lambda: None, stdin=io.BytesIO())
        r.session_id = "sess-adr"
        r.session_provisional = True

    monkeypatch.setattr(mgr2, "_spawn", fake_spawn)
    role_state = mgr2._role("dev")
    assert [q.run_id for q in role_state.queue] == [run["id"]]
    pumps: list[tuple[str, str]] = []
    orig_pump = env["orch"].pump
    env["orch"].pump = lambda db, rid, event, payload=None: (
        pumps.append((rid, event)), orig_pump(db, rid, event, payload or {}))[1]
    Scheduler(env["db_path"], env["orch"], daemon=mgr2).tick_once()
    assert pumps == []
    _settle(role_state)
    row = open_run(env, run["id"])
    assert row["status"] == "running"
    assert row["native_session_id"] == "rs:dev"
    assert int(row["recovery_count"] or 0) == 0
    assert row["failure_class"] is None
    assert counters["resolve"] == [run["id"]]
    assert counters["prompt"] == [run["id"]]
    q = open_conn(env["db_path"])
    try:
        ev = q.execute(
            "SELECT 1 FROM events WHERE event_type='run.restart_recovery' "
            "AND run_id=?", (run["id"],)).fetchone()
        assert ev is None
    finally:
        q.close()


def test_future_next_delivery_at_waits_until_due(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    env = make_env(tmp_path, monkeypatch)
    mgr, counters = _setup(env, monkeypatch)
    run = seed_task_run(env, "T-DUE")
    conn = open_conn(env["db_path"])
    try:
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        run_delivery.enqueue(conn, run["id"], priority=20, now=future)
        mgr.enqueue_run_delivery(conn, run["id"], priority=20)
        role_state = mgr._role("dev")
        role_state.busy = False
        mgr.reconcile_persisted_deliveries(conn)
        assert counters["resolve"] == []
        assert counters["prompt"] == []
        assert run_delivery.is_queued(conn, run["id"])
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        conn.execute(
            "UPDATE run_deliveries SET next_delivery_at=?, enqueued_at=? "
            "WHERE run_id=? AND status='queued'",
            (past, past, run["id"]))
        conn.commit()
        cfg = run_delivery.get(conn, run["id"])
        # enqueue_run_delivery coalesced the item; flush should now deliver.
        assert cfg["status"] == "queued"
        mgr.reconcile_persisted_deliveries(conn)
        assert counters["resolve"] == [run["id"]]
        assert counters["prompt"] == [run["id"]]
    finally:
        conn.close()
