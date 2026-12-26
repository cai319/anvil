"""Real pipe backpressure and completion races at the scheduler/daemon boundary."""
from contextlib import closing
import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from anvil.db import open_conn
from anvil.services import delivery_writer, run_delivery
from tests.graph.conftest import make_env, seed_task_run
from tests.graph.test_run_delivery_flow import _setup, _restore_manager  # noqa: F401
from tests.test_run_delivery_retry import _Plan


@pytest.fixture
def queue(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    mgr, _ = _setup(env, monkeypatch)
    with closing(open_conn(env["db_path"])) as db:
        plan = _Plan()
        mgr.on_resolve_delivery = lambda *args: plan
        yield env, mgr, db


def test_real_pipe_stall_does_not_block_other_roles_or_ack(tmp_path, monkeypatch, queue):
    env, mgr, db = queue
    run = seed_task_run(env, "T-slow")["id"]
    from anvil.services import roles, role_space
    roles.create(db, slug="qa", display_name="QA", definition={
        "runtime": {"id": "claude-code"}, "workspace": {"home": "agents/qa/", "repos": []},
        "tools": {}, "concurrency": {}})
    role_space.publish(db, "qa", actor="human")
    other = seed_task_run(env, "T-fast", role="qa")["id"]
    db.execute("UPDATE runs SET wake_note='must survive' WHERE id=?", (run,))
    db.commit()
    monkeypatch.setattr(delivery_writer, "STDIN_TIMEOUT_SECONDS", 5 if os.name == "nt" else 2)
    # Grow only the frame, independent of the prompt budget and rendering.
    from anvil.services import delivery_queue
    original = delivery_queue.frame_user_message
    monkeypatch.setattr(delivery_queue, "frame_user_message",
                        lambda text: original(text + "x" * 400_000))
    received = tmp_path / "size.txt"
    children = []

    def spawn(conn, role, spec):
        program = ("import time; time.sleep(12)" if role.role == "dev" else
                   "import sys, time, pathlib; time.sleep(.05); "
                   "data=sys.stdin.buffer.readline(); "
                   "pathlib.Path(sys.argv[1]).write_text(str(len(data)))")
        args = ["-u", "-c", program, str(received)]
        if os.name == "nt":
            from anvil.sandbox.backends.windows_job import WindowsJobBackend
            from anvil.sandbox.ports import SpawnRequest
            backend = WindowsJobBackend()
            monkeypatch.setattr("anvil.services.sandbox.get_backend", lambda: backend)
            req = SpawnRequest(executable=sys.executable, args=args, cwd=str(tmp_path),
                               env=os.environ.copy(), instance_id=f"pipe-{role.role}-{os.getpid()}")
            role.proc = backend.spawn_persistent(req).popen
        else:
            role.proc = subprocess.Popen([sys.executable, *args],
                                         stdin=subprocess.PIPE, start_new_session=True)
        children.append(role.proc)

    monkeypatch.setattr(mgr, "_spawn", spawn)
    try:
        assert mgr.enqueue_run_delivery(db, run)["queued"]
        role = mgr._role("dev")
        flight = role.pending_write
        assert flight and mgr.delivery_in_progress("dev", run)
        assert not db.in_transaction
        assert db.execute("SELECT status FROM runs WHERE id=?", (run,)).fetchone()[0] == "running"
        assert mgr.enqueue_run_delivery(db, run)["queued"] and not role.queue
        mgr.reconcile_persisted_deliveries(db)
        # Run actual scheduler passes while the pipe remains blocked.
        from anvil.scheduler import Scheduler
        scheduler = Scheduler(env["db_path"], env["orch"], daemon=mgr)
        for _ in range(2):
            scheduler.tick_once()
            assert not flight.done.is_set()
        result = mgr.enqueue_run_delivery(db, other)
        assert result["queued"]
        fast = mgr._role("qa").pending_write
        if fast:
            assert fast.done.wait(4)
        assert run_delivery.get(db, other)["status"] == "delivered"
        assert not flight.done.is_set()
        assert children[1].wait(timeout=4) == 0
        assert int(received.read_text()) > 400_000
        assert flight.done.wait(8)
        assert flight.drained.wait(3)
        assert not mgr.delivery_in_progress("dev", run)
        assert children[0].poll() is not None
        assert not role.busy and role.proc is None
        row = run_delivery.get(db, run)
        assert (row["status"], row["attempts"], row["dropped_reason"]) == (
            "queued", 1, "stdin_timeout")
        assert row["next_delivery_at"]
        assert db.execute("SELECT wake_note FROM runs WHERE id=?", (run,)).fetchone()[0] == "must survive"
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)
            child.stdin.close()


@pytest.mark.parametrize("race", ["lost_claim", "cancel", "replaced", "timeout", "late_note"])
def test_flush_fenced_on_owner_change(monkeypatch, queue, race):
    env, mgr, db = queue
    run = seed_task_run(env, "T-flush")["id"]
    db.execute("UPDATE runs SET wake_note='original' WHERE id=?", (run,))
    db.commit()
    started, release = threading.Event(), threading.Event()

    class SlowFlush:
        def write(self, data):
            return len(data)

        def flush(self):
            started.set()
            release.wait(8)

        def close(self):
            assert release.is_set()

    proc = SimpleNamespace(stdin=SlowFlush(), pid=42, poll=lambda: None)
    monkeypatch.setattr(mgr, "_spawn", lambda conn, r, spec: setattr(r, "proc", proc))

    def terminate(child, *, graceful):
        assert child is proc and (release.is_set() or not graceful)
        child.poll = lambda: -1

    monkeypatch.setattr("anvil.services.sandbox.terminate_process", terminate)
    if race == "timeout":
        monkeypatch.setattr(delivery_writer, "STDIN_TIMEOUT_SECONDS", .3)
    try:
        assert mgr.enqueue_run_delivery(db, run)["queued"]
        role = mgr._role("dev")
        flight = role.pending_write
        assert started.wait(3)
        assert run_delivery.get(db, run)["status"] == "delivering"
        assert not flight.done.is_set()
        if race == "lost_claim":
            run_delivery.reset_delivering(db)
            assert run_delivery.claim_delivery(db, run, worker_id="other-owner")
        elif race == "cancel":
            assert mgr.clear_run("dev", run)
            assert proc.poll() == -1
        elif race == "replaced":
            with role.lock:
                role.proc_generation += 1
                role.proc = None
        elif race == "late_note":
            db.execute("UPDATE runs SET wake_note='new' WHERE id=?", (run,))
            db.commit()
        elif race == "timeout":
            assert flight.done.wait(3)
            assert role.writer_blocked()
        release.set()
        assert flight.drained.wait(3) and flight.done.wait(3)
        assert not mgr.delivery_in_progress("dev", run)
        row = run_delivery.get(db, run)
        assert row["status"] == {"cancel": "dropped", "late_note": "delivered",
                                 "timeout": "queued"}.get(race, "delivering")
        note = db.execute("SELECT wake_note FROM runs WHERE id=?", (run,)).fetchone()[0]
        assert note == ("new" if race == "late_note" else "original")
        if race == "lost_claim":
            assert row["attempts"] == 2
    finally:
        release.set()
        proc.poll = lambda: -1


def test_short_writes_and_flush():
    chunks = []

    class Stream:
        def write(self, data):
            chunks.append(bytes(data[:3]))
            return len(chunks[-1])

        def flush(self):
            chunks.append(b"done")

    delivery_writer.write_frame(Stream(), b"abcdefgh")
    assert chunks == [b"abc", b"def", b"gh", b"done"]
