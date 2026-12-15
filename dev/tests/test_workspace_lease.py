"""v1.86.1: one task workspace has one writer at a time.

Every role executes in the same task worktree; without a write lease concurrent
turns can overwrite each other's files. The runtime acquires a task lease for
the duration of a turn and releases it on process exit/kill.
"""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import leases
from anvil.services.daemon_common import _Role
from anvil.services.delivery_queue import DeliveryQueueMixin
from anvil.services.runtime_process import RuntimeProcessMixin
from anvil.util import ConflictError


class _Harness(RuntimeProcessMixin):
    def _log(self, role: str, message: str) -> None:  # pragma: no cover
        pass


def _role(slug: str, task_id: str, run_id: str) -> _Role:
    role = _Role(role=slug)
    role.current_task_id = task_id
    role.current_run_id = run_id
    return role


def test_one_task_workspace_has_exactly_one_writer(tmp_path, monkeypatch):
    conn = db.connect(str(tmp_path / "lease.db"))
    try:
        harness = _Harness()
        first = _role("designer", "T1", "R1")
        harness._acquire_workspace_lease(conn, first)
        assert first.workspace_lease_id
        assert leases.active(
            conn, "task", "workspace:T1")["holder"] == "designer"

        monkeypatch.setattr(config, "WORKSPACE_LEASE_WAIT_SECONDS", 0)
        second = _role("developer", "T1", "R2")
        with pytest.raises(ConflictError):
            harness._acquire_workspace_lease(conn, second)
        assert second.workspace_lease_id is None

        harness._release_workspace_lease(conn, first)
        assert first.workspace_lease_id is None
        assert leases.active(conn, "task", "workspace:T1") is None
        harness._acquire_workspace_lease(conn, second)
        assert second.workspace_lease_id
    finally:
        conn.close()


def test_different_tasks_do_not_block_each_other(tmp_path):
    conn = db.connect(str(tmp_path / "lease2.db"))
    try:
        harness = _Harness()
        a = _role("designer", "T1", "R1")
        b = _role("developer", "T2", "R2")
        harness._acquire_workspace_lease(conn, a)
        harness._acquire_workspace_lease(conn, b)
        assert a.workspace_lease_id and b.workspace_lease_id
    finally:
        conn.close()


def test_release_is_idempotent_and_clears_the_binding(tmp_path):
    conn = db.connect(str(tmp_path / "lease3.db"))
    try:
        harness = _Harness()
        role = _role("designer", "T1", "R1")
        harness._acquire_workspace_lease(conn, role)
        harness._release_workspace_lease(conn, role)
        harness._release_workspace_lease(conn, role)  # no-op
        assert role.workspace_lease_id is None
        assert role.workspace_lease_task is None
    finally:
        conn.close()


class _ProcessHarness(DeliveryQueueMixin, RuntimeProcessMixin):
    """Minimal runtime harness for the release-on-exit / release-on-kill seams."""

    def __init__(self, db_path: str) -> None:
        import threading

        self.db_path = db_path
        self._shutting_down = False
        self._stop = threading.Event()
        self.on_exit = None
        self.on_context_overflow = None

    def _log(self, role: str, message: str) -> None:  # pragma: no cover
        pass

    def _db_upsert(self, conn, r, **kwargs) -> None:  # pragma: no cover
        pass


class _ExitedProc:
    """A process that has already reached EOF and exit code 0."""

    def __init__(self, stdin=None) -> None:
        self.stdout = iter(())
        self.stdin = stdin

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def kill(self):  # pragma: no cover
        pass

    def terminate(self):  # pragma: no cover
        pass


def test_process_exit_releases_workspace_lease(tmp_path):
    path = str(tmp_path / "lease-exit.db")
    conn = db.connect(path)
    harness = _ProcessHarness(path)
    try:
        role = _role("designer", "T-EXIT", "R-EXIT")
        harness._acquire_workspace_lease(conn, role)
        assert leases.active(conn, "task", "workspace:T-EXIT") is not None
        role.session_id = "sess-exit"
        role.proc = _ExitedProc()

        harness._reader_loop(role)

        assert role.workspace_lease_id is None
        assert leases.active(conn, "task", "workspace:T-EXIT") is None
    finally:
        conn.close()


def test_process_kill_releases_workspace_lease(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from anvil.services import runtime_process

    path = str(tmp_path / "lease-kill.db")
    conn = db.connect(path)
    harness = _ProcessHarness(path)
    try:
        role = _role("designer", "T-KILL", "R-KILL")
        harness._acquire_workspace_lease(conn, role)
        assert leases.active(conn, "task", "workspace:T-KILL") is not None
        role.proc = SimpleNamespace(
            poll=lambda: None, stdin=None,
            terminate=lambda: None, kill=lambda: None, wait=lambda timeout=None: 0)
        monkeypatch.setattr(
            runtime_process.sandbox_service, "terminate_process",
            lambda proc, graceful=True: None)

        harness._kill_locked(role, graceful=True)

        assert role.workspace_lease_id is None
        assert leases.active(conn, "task", "workspace:T-KILL") is None
    finally:
        conn.close()
