"""#454: role process memory governance and observability."""
from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import pytest

from anvil import config
from anvil.db import connect, open_conn
from anvil.services import run_delivery
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.services.daemon import DaemonManager
from anvil.services.daemon_common import _Queued

FAKE_RUNTIME = '''
import json, os, sys, time
mode = "resume" if "--resume" in sys.argv else "new"
sid = sys.argv[sys.argv.index("--resume" if mode == "resume" else "--session-id") + 1]
with open(os.environ["FAKE_ARGV_LOG"], "a") as f:
    f.write(mode + " " + sid + "\\n")
context_tokens = int(os.environ.get("FAKE_CONTEXT_TOKENS", "10"))
turn_delay = float(os.environ.get("FAKE_TURN_DELAY", "0"))
print(json.dumps({"type": "system", "subtype": "init", "session_id": sid,
                  "model": "fake-1m"}), flush=True)
for line in sys.stdin:
    if turn_delay:
        time.sleep(turn_delay)
    print(json.dumps({"type": "assistant", "message": {
        "model": "fake-1m",
        "content": [{"type": "text", "text": "working"}],
        "usage": {"input_tokens": context_tokens, "output_tokens": 2}}}),
        flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "result": "OK"}),
          flush=True)
'''


def _wait(predicate, timeout=6.0):
    # Monotonic: wall-clock jumps on shared/VM hosts must not expire the wait.
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    fake = tmp_path / "fake_runtime.py"
    fake.write_text(FAKE_RUNTIME, encoding="utf-8")
    log = tmp_path / "argv.log"
    db_path = str(tmp_path / "roles.db")
    conn = connect(db_path)
    mgr = DaemonManager(
        db_path, enabled=False, idle_release_minutes=1,
        max_consecutive_turns=0, rss_budget_mib=0)
    yield conn, mgr, fake, log
    try:
        mgr.shutdown()
    except Exception:  # noqa: BLE001
        pass
    conn.close()


def _run_status(db_path, run_id):
    c = open_conn(db_path)
    try:
        row = runs_service.get_run(c, run_id)
        return row["status"] if row else None
    finally:
        c.close()


def _deliver(mgr, conn, fake, log, run_id, task_id=None, text="work",
             extra_env=None):
    runs_service.set_status(conn, run_id, "running")
    return mgr.ensure_and_deliver(
        conn, "qa-role", executable=sys.executable,
        args_new=[str(fake), "--session-id", "{{session_id}}"],
        args_resume=[str(fake), "--resume", "{{session_id}}"],
        ctx={}, cwd=str(fake.parent),
        env={"FAKE_ARGV_LOG": str(log), **(extra_env or {})},
        prompt=text, run_id=run_id, task_id=task_id,
    )


def _slot(db_path, role="qa-role", key=None):
    c = open_conn(db_path)
    try:
        if key is None:
            row = c.execute(
                "SELECT * FROM role_task_sessions WHERE role_slug=? "
                "ORDER BY updated_at DESC LIMIT 1", (role,)).fetchone()
        else:
            row = c.execute(
                "SELECT * FROM role_task_sessions WHERE role_slug=? AND task_key=?",
                (role, key)).fetchone()
        return dict(row) if row is not None else None
    finally:
        c.close()


def _audit_actions(db_path, action):
    c = open_conn(db_path)
    try:
        return [dict(r) for r in c.execute(
            "SELECT * FROM audit WHERE role_slug='qa-role' AND action=? "
            "ORDER BY id", (action,)).fetchall()]
    finally:
        c.close()


def _wait_for_first_recycle(mgr):
    # The process exits before the slot and counters are updated. The audit
    # is committed after both, so it also distinguishes a recycle from a crash.
    assert _wait(lambda: _audit_actions(mgr.db_path, "role.process_recycled"))
    st = mgr.status("qa-role")
    assert st["alive"] is False
    assert st["recycle_count"] == 1
    return st


def _run_row(db_path, run_id):
    c = open_conn(db_path)
    try:
        return runs_service.get_run(c, run_id)
    finally:
        c.close()



class FakeProc:
    def __init__(self, pid: int = 4242, alive: bool = True) -> None:
        self.pid = pid
        self.alive = alive

    def poll(self):
        return None if self.alive else 0


def test_role_runtime_status_exposes_memory_metrics(tmp_path, monkeypatch):
    db_path = str(tmp_path / "metrics.db")
    connect(db_path).close()
    mgr = DaemonManager(
        db_path, enabled=False, max_consecutive_turns=20, rss_budget_mib=512)
    r = mgr._role("qa")
    r.proc = FakeProc(pid=4242)
    r.context_tokens = 1234
    r.queue = [
        _Queued(run_id="R1", task_id="T1"),
        _Queued(run_id="R2", task_id="T2"),
    ]
    r.active_subagents = {
        "tu-1": {"tool_use_id": "tu-1", "status": "running"},
    }
    r.consecutive_turns = 3
    r.total_turns = 7
    r.recycle_count = 1
    r.last_recycle_reason = "max_turns"
    r.last_recycle_at = "2026-01-01T00:00:00+00:00"
    monkeypatch.setattr(
        mgr, "_sample_role_rss", lambda role: 200 * 1024 * 1024)

    st = mgr.status("qa")

    assert st["rss_bytes"] == 200 * 1024 * 1024
    assert st["rss_mib"] == 200.0
    assert st["rss_budget_mib"] == 512
    assert st["context_tokens"] == 1234
    assert st["queue_len"] == 2
    assert st["active_subagents"][0]["tool_use_id"] == "tu-1"
    assert st["consecutive_turns"] == 3
    assert st["max_consecutive_turns"] == 20
    assert st["recycle_count"] == 1
    assert st["last_recycle_reason"] == "max_turns"
    assert st["last_recycle_at"] == "2026-01-01T00:00:00+00:00"


def test_idle_recycle_persists_slot_and_resumes_without_failure(env):
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task A")
    run = runs_service.create_run(conn, "qa-role", task["id"], prompt="work")
    exits: list[tuple] = []
    mgr.on_exit = lambda *a, **k: exits.append((a, k))

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="A1")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = mgr.status("qa-role")
    assert st["alive"] is True
    sid = st["session_id"]
    slot = _slot(mgr.db_path, key=task["id"])
    assert slot["session_id"] == sid
    assert slot["status"] == "idle"

    r = mgr._role("qa-role")
    r.last_active = 1000.0
    mgr._scan_idle_roles(now=1000.0 + 61.0)

    st = mgr.status("qa-role")
    assert st["alive"] is False
    assert st["recycle_count"] == 1
    assert st["last_recycle_reason"] == "idle_timeout"
    assert st["consecutive_turns"] == 0
    assert exits == [], "planned recycle must not report agent exit/failure"
    assert _run_status(mgr.db_path, run["id"]) == "suspended"
    run_row = _run_row(mgr.db_path, run["id"])
    assert run_row["failure_class"] is None
    assert int(run_row["recovery_count"] or 0) == 0
    slot = _slot(mgr.db_path, key=task["id"])
    assert slot["session_id"] == sid
    assert slot["status"] == "idle"

    audits = _audit_actions(mgr.db_path, "role.process_recycled")
    assert len(audits) == 1
    assert '"reason": "idle_timeout"' in audits[0]["payload_json"]

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="A2")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    lines = [line.split() for line in log.read_text().splitlines()]
    assert lines == [["new", sid], ["resume", sid]]


def test_turn_limit_recycle_persists_slot_and_resumes_without_failure(env):
    conn, mgr, fake, log = env
    mgr.max_consecutive_turns = 2
    task = tasks_service.create(conn, title="Task T")
    run = runs_service.create_run(conn, "qa-role", task["id"], prompt="work")
    exits: list[tuple] = []
    mgr.on_exit = lambda *a, **k: exits.append((a, k))

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="T1")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = mgr.status("qa-role")
    assert st["alive"] is True
    assert st["consecutive_turns"] == 1
    sid = st["session_id"]

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="T2")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = _wait_for_first_recycle(mgr)
    assert st["consecutive_turns"] == 0
    assert st["total_turns"] == 2
    assert st["last_recycle_reason"] == "max_turns"
    assert exits == []
    row = _run_row(mgr.db_path, run["id"])
    assert row["status"] == "suspended"
    assert row["failure_class"] is None
    slot = _slot(mgr.db_path, key=task["id"])
    assert slot["session_id"] == sid
    assert slot["status"] == "idle"

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="T3")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    lines = [line.split() for line in log.read_text().splitlines()]
    assert lines == [["new", sid], ["resume", sid]]


def test_rss_budget_recycle_persists_slot_and_resumes_without_failure(
        env, monkeypatch):
    conn, mgr, fake, log = env
    mgr.rss_budget_mib = 100
    monkeypatch.setattr(mgr, "_sample_role_rss", lambda role: 150 * 1024 * 1024)
    task = tasks_service.create(conn, title="Task M")
    run = runs_service.create_run(conn, "qa-role", task["id"], prompt="work")
    exits: list[tuple] = []
    mgr.on_exit = lambda *a, **k: exits.append((a, k))

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="M1")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = _wait_for_first_recycle(mgr)
    assert st["last_recycle_reason"] == "rss_budget"
    assert st["last_recycle_rss_bytes"] == 150 * 1024 * 1024
    assert exits == []
    row = _run_row(mgr.db_path, run["id"])
    assert row["status"] == "suspended"
    assert row["failure_class"] is None
    slot = _slot(mgr.db_path, key=task["id"])
    sid = slot["session_id"]
    assert sid
    assert slot["status"] == "idle"

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="M2")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    lines = [line.split() for line in log.read_text().splitlines()]
    assert lines == [["new", sid], ["resume", sid]]


@pytest.mark.parametrize("with_child", [False, True])
def test_idle_scan_recycles_when_idle_process_exceeds_rss_budget(
        env, monkeypatch, with_child):
    from anvil.services import background_wait

    conn, mgr, fake, log = env
    mgr.idle_release_minutes = 60
    mgr.rss_budget_mib = 100
    rss = {"value": 50 * 1024 * 1024}
    monkeypatch.setattr(mgr, "_sample_role_rss", lambda role: rss["value"])
    task = tasks_service.create(conn, title="Task I")
    run = runs_service.create_run(conn, "qa-role", task["id"], prompt="work")
    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="I1")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = mgr.status("qa-role")
    assert st["alive"] is True
    sid = st["session_id"]

    rss["value"] = 120 * 1024 * 1024
    r = mgr._role("qa-role")
    if with_child:
        clock = 0
        monkeypatch.setattr(background_wait, "monotonic", lambda: clock)
        with r.lock:
            r.background_wait.observe(run["id"], r.proc_generation, {
                "type": "system", "subtype": "task_started",
                "task_type": "local_agent", "task_id": "child"})
            mgr._release_reminder_process(conn, r, run["id"], {"was_alive": 0})
        assert not mgr.recycle_process("qa-role")
        clock = background_wait.QUIET_SECONDS - 1
        mgr._scan_idle_roles(now=r.last_active + clock)
        assert mgr.status("qa-role")["alive"]
        clock += 1
    mgr._scan_idle_roles(now=(r.last_active or 0) + 1.0)
    st = mgr.status("qa-role")
    assert st["alive"] is False
    assert st["recycle_count"] == 1
    assert st["last_recycle_reason"] == "rss_budget"
    assert _slot(mgr.db_path, key=task["id"])["session_id"] == sid


def test_recycle_between_queued_items_preserves_serial_single_process(env):
    conn, mgr, fake, log = env
    mgr.max_consecutive_turns = 1
    task = tasks_service.create(conn, title="Task Q")
    ra = runs_service.create_run(conn, "qa-role", task["id"], prompt="a")
    rb = runs_service.create_run(conn, "qa-role", task["id"], prompt="b")
    exits: list[tuple] = []
    mgr.on_exit = lambda *a, **k: exits.append((a, k))

    spawned: list[tuple[int, str | None, bool]] = []
    orig_spawn = mgr._spawn

    def tracked_spawn(conn_, r, spec):
        if r.proc is not None:
            assert r.proc.poll() is not None, "role must have at most one live process"
        orig_spawn(conn_, r, spec)
        spawned.append((r.proc.pid, r.session_id, r.spawned_with_resume))

    mgr._spawn = tracked_spawn  # type: ignore[method-assign]

    _deliver(mgr, conn, fake, log, ra["id"], task_id=task["id"], text="A1",
             extra_env={"FAKE_TURN_DELAY": "0.4"})
    assert _wait(lambda: mgr.status("qa-role")["status"] == "busy", timeout=2)
    queued = _deliver(mgr, conn, fake, log, rb["id"], task_id=task["id"],
                      text="B1")
    assert queued["queued"] is True

    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended",
                 timeout=10)
    assert _run_status(mgr.db_path, ra["id"]) == "suspended"
    assert exits == []
    assert len(spawned) == 2
    assert spawned[0][2] is False
    assert spawned[1][2] is True
    assert spawned[0][1] == spawned[1][1]
    assert spawned[0][0] != spawned[1][0]
    lines = [line.split() for line in log.read_text().splitlines()]
    assert lines == [["new", spawned[0][1]], ["resume", spawned[0][1]]]
    row = _run_row(mgr.db_path, rb["id"])
    assert row["status"] == "suspended"
    assert row["failure_class"] is None


def test_recycle_next_wake_rotates_when_context_over_budget(
        env, monkeypatch):
    conn, mgr, fake, log = env
    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 200_000)
    task = tasks_service.create(conn, title="Task R")
    run = runs_service.create_run(conn, "qa-role", task["id"], prompt="work")
    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="R1",
             extra_env={"FAKE_CONTEXT_TOKENS": "120000"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = mgr.status("qa-role")
    assert st["alive"] is True
    sid1 = st["session_id"]

    # Recycle now; the existing resume predicate must rotate because the
    # persisted slot is over the lowered CIC threshold.
    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 100_000)
    assert mgr.recycle_process("qa-role", "max_turns") is True
    assert mgr.status("qa-role")["alive"] is False

    _deliver(mgr, conn, fake, log, run["id"], task_id=task["id"], text="R2",
             extra_env={"FAKE_CONTEXT_TOKENS": "120000"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    lines = [line.split() for line in log.read_text().splitlines()]
    assert lines[0] == ["new", sid1]
    assert lines[1][0] == "new"
    assert lines[1][1] != sid1


def _busy_queue_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    db_path = str(tmp_path / "queue-memory.db")
    conn = connect(db_path)
    mgr = DaemonManager(db_path, enabled=False)
    r = mgr._role("qa-role")
    r.busy = True
    r.proc = FakeProc(pid=9001)
    r.current_run_id = "BUSY-RUN"
    r.current_task_id = "BUSY-TASK"
    return conn, mgr, db_path


def _plan(run_id):
    return SimpleNamespace(
        executable="claude", args_new=[], args_resume=[], ctx={}, cwd=".",
        env={}, model_pool=[], context_window_floor=None,
        runtime_id="claude-code", workspace_path=".", timeout_seconds=1.0,
        sandbox_policy={}, prompt=f"RENDERED-{run_id}", wake_note=None,
        task_id=None, slice_key=None, slice_id=None, stage=None)


def test_queued_items_keep_lightweight_refs_only(tmp_path, monkeypatch):
    conn, mgr, _db_path = _busy_queue_env(tmp_path, monkeypatch)
    try:
        task_ids = []
        run_ids = []
        giant = "X" * 200_000
        for i in range(8):
            task = tasks_service.create(conn, title=f"Task {i}")
            task_ids.append(task["id"])
            for j in range(2):
                run = runs_service.create_run(
                    conn, "qa-role", task["id"], prompt=giant)
                run_ids.append(run["id"])
                result = mgr.enqueue_run_delivery(conn, run["id"], priority=100)
                assert result["queued"] is True
        r = mgr._role("qa-role")
        assert len(r.queue) == 16
        for item in r.queue:
            assert item.persistent is True
            assert item.lazy is True
            assert item.text == ""
            assert item.spec is None
            assert item.wake_memo is None
            assert item.run_id in run_ids
            assert item.task_id in task_ids
            assert "X" * 100 not in repr(vars(item))
        persisted = run_delivery.queued_for_role(conn, "qa-role")
        assert len(persisted) == 16
        assert all("prompt" not in row for row in persisted)

        # Delivery-time rendering: only the head item resolves a plan and gets
        # a prompt/spawn spec; the remaining queue stays lightweight.
        resolved: list[str] = []
        delivered: list[_Queued] = []
        mgr.on_resolve_delivery = lambda conn_, rid: (
            resolved.append(rid), _plan(rid))[1]
        monkeypatch.setattr(
            mgr, "_switch_context_locked",
            lambda conn_, role, item: delivered.append(item) or True)
        r.busy = False
        r.proc = None
        r.current_run_id = None
        r.current_task_id = None
        conn.execute("UPDATE runs SET status='projecting' WHERE id=?",
                     (r.queue[0].run_id,))
        conn.commit()
        head_id = r.queue[0].run_id
        mgr._flush_next_locked(conn, r)

        assert resolved == [head_id]
        assert len(delivered) == 1
        assert delivered[0].run_id == head_id
        assert delivered[0].lazy is False
        assert delivered[0].text == f"RENDERED-{head_id}"
        assert delivered[0].spec is not None
        assert len(r.queue) == 15
        for item in r.queue:
            assert item.lazy is True
            assert item.text == ""
            assert item.spec is None
    finally:
        conn.close()
        mgr.shutdown()


def test_duplicate_wake_does_not_attach_heavy_payload_to_lazy_queue(
        tmp_path, monkeypatch):
    conn, mgr, _db_path = _busy_queue_env(tmp_path, monkeypatch)
    try:
        task = tasks_service.create(conn, title="Task W")
        run = runs_service.create_run(
            conn, "qa-role", task["id"], prompt="X" * 200_000)
        mgr.enqueue_run_delivery(conn, run["id"], priority=50)
        r = mgr._role("qa-role")
        queued = next(q for q in r.queue if q.run_id == run["id"])
        assert queued.lazy is True and queued.spec is None and queued.text == ""

        mgr.ensure_and_deliver(
            conn, "qa-role", executable="claude", args_new=["--new"],
            args_resume=["--resume"], ctx={"big": "Y" * 100_000},
            cwd=".", env={"K": "V" * 100_000},
            prompt="H" * 200_000, run_id=run["id"], task_id=task["id"])

        queued = next(q for q in r.queue if q.run_id == run["id"])
        assert queued.persistent is True
        assert queued.lazy is True
        assert queued.spec is None
        assert queued.text == ""
        assert queued.task_id == task["id"]
    finally:
        conn.close()
        mgr.shutdown()
