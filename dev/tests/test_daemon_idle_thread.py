"""Daemon idle-thread lifecycle regressions.

The idle scanner is a single process-wide thread. A thread object can only be
started once, so after an unexpected exit every later spawn must create a new
Thread instead of calling ``start()`` on the dead object.
"""
from __future__ import annotations

import threading
import time

from anvil.services.daemon import DaemonManager
from anvil.services.daemon_common import _Role


def _manager(tmp_path) -> DaemonManager:
    # enabled=False skips DB healing; tests opt into the idle thread explicitly.
    return DaemonManager(str(tmp_path / "idle.db"), enabled=False)


def test_ensure_idle_thread_recreates_after_exit(tmp_path):
    mgr = _manager(tmp_path)
    mgr.enabled = True
    finished = threading.Event()

    def loop() -> None:
        finished.set()

    mgr._idle_loop = loop  # type: ignore[method-assign]
    mgr._ensure_idle_thread()
    first = mgr._idle_thread
    assert first is not None
    first.join(timeout=2)
    assert finished.is_set()
    assert not first.is_alive()

    # The old implementation called start() on this same dead Thread and raised
    # RuntimeError("threads can only be started once").
    mgr._ensure_idle_thread()
    second = mgr._idle_thread
    assert second is not None
    assert second is not first
    second.join(timeout=2)
    assert not second.is_alive()


def test_ensure_idle_thread_is_idempotent_while_alive(tmp_path):
    mgr = _manager(tmp_path)
    mgr.enabled = True
    release = threading.Event()

    def loop() -> None:
        release.wait(2)

    mgr._idle_loop = loop  # type: ignore[method-assign]
    mgr._ensure_idle_thread()
    first = mgr._idle_thread
    mgr._ensure_idle_thread()
    assert mgr._idle_thread is first
    release.set()
    first.join(timeout=2)


def test_ensure_idle_thread_honors_disabled_and_stop(tmp_path):
    mgr = _manager(tmp_path)
    mgr._ensure_idle_thread()
    assert mgr._idle_thread is None

    mgr.enabled = True
    mgr._stop.set()
    mgr._ensure_idle_thread()
    assert mgr._idle_thread is None


def test_idle_loop_survives_one_bad_role(tmp_path):
    mgr = _manager(tmp_path)
    mgr.idle_release_minutes = 0
    bad = _Role(role="bad")
    good = _Role(role="good")
    for role in (bad, good):
        role.proc = object()  # type: ignore[assignment]
        role.busy = False
        role.queue = []
        role.last_active = 0
    mgr._roles = {"bad": bad, "good": good}

    killed: list[str] = []

    def slot_persist(role, status=None, conn=None):
        if role.role == "bad":
            raise RuntimeError("bad role failed during idle scan")

    mgr._slot_persist = slot_persist  # type: ignore[method-assign]
    mgr._kill_locked = (  # type: ignore[method-assign]
        lambda role, graceful=True: killed.append(role.role))

    class _Stop:
        def __init__(self) -> None:
            self.calls = 0

        def wait(self, timeout: float) -> bool:
            self.calls += 1
            return self.calls > 1

        def is_set(self) -> bool:
            return False

    mgr._stop = _Stop()  # type: ignore[assignment]
    mgr._idle_loop()

    # The bad role raised, but the scanner continued to the good role.
    assert killed == ["good"]
    time.sleep(0.01)
