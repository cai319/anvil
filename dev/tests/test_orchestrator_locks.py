"""P2-3: Orchestrator per-run lock table must stay bounded for long runs."""
from __future__ import annotations

import threading

from anvil.graph.orchestrator import Orchestrator


class FakeGraph:
    """Minimal graph: records invocations and can block inside a run lock."""

    def __init__(self, block_run: str | None = None) -> None:
        self.calls: list[str] = []
        self.block_run = block_run
        self.started = threading.Event()
        self.release = threading.Event()
        self.active: dict[str, int] = {}
        self.max_active = 0
        self._guard = threading.Lock()

    def invoke(self, _state, config) -> None:
        run_id = config["configurable"]["thread_id"]
        with self._guard:
            self.active[run_id] = self.active.get(run_id, 0) + 1
            self.max_active = max(self.max_active, self.active[run_id])
        try:
            self.calls.append(run_id)
            if run_id == self.block_run:
                self.started.set()
                self.release.wait(timeout=5)
        finally:
            with self._guard:
                self.active[run_id] -= 1

    def get_state(self, _config):
        return type("State", (), {"next": []})()


def test_lock_table_is_bounded_after_many_runs():
    orch = Orchestrator(FakeGraph(), None, max_locks=4)

    for i in range(50):
        orch.pump("/tmp/unused.db", f"run-{i}", "wake")

    assert len(orch._locks) <= 4


def test_same_run_is_serialized_across_threads():
    graph = FakeGraph()
    orch = Orchestrator(graph, None, max_locks=16)

    threads = [
        threading.Thread(target=orch.pump, args=("/tmp/unused.db", "run-x", "wake"))
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert graph.max_active == 1
    assert len(graph.calls) == 8


def test_active_run_lock_is_not_evicted_while_held():
    graph = FakeGraph(block_run="run-a")
    orch = Orchestrator(graph, None, max_locks=1)

    holder = threading.Thread(
        target=orch.pump, args=("/tmp/unused.db", "run-a", "wake"))
    holder.start()
    assert graph.started.wait(timeout=5)

    # A second run needs a lock while the first is still held. Eviction must not
    # remove the active lock (that would allow concurrent execution of run-a).
    orch.pump("/tmp/unused.db", "run-b", "wake")

    graph.release.set()
    holder.join(timeout=5)
    assert graph.max_active == 1
    assert len(orch._locks) <= 1


def test_locks_are_reacquired_after_eviction():
    graph = FakeGraph()
    orch = Orchestrator(graph, None, max_locks=1)

    orch.pump("/tmp/unused.db", "run-1", "wake")
    orch.pump("/tmp/unused.db", "run-2", "wake")
    # run-1 was evicted; a new run-1 invocation must still work and re-serialize.
    orch.pump("/tmp/unused.db", "run-1", "wake")

    assert "run-1" in graph.calls
    assert graph.max_active == 1
