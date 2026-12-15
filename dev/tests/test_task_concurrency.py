"""并发闸门与 claim 归属：以活跃 run 计数，空闲 claim 不占额度。"""
from __future__ import annotations

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.util import ConflictError


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "c.db"))
    roles_service.create(c, slug="worker", display_name="Worker", definition={
        "runtime": {"id": "claude-code"},
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": []},
    })
    yield c
    c.close()


def _task(conn, tid):
    return tasks_service.create(conn, id=tid, title=tid, created_by="human")


def test_idle_claims_do_not_consume_concurrency(conn):
    """两个没有 run 的 claim 不应占满 max_parallel=2，第三个 claim 仍可成功。"""
    for tid in ("T-A", "T-B", "T-C"):
        _task(conn, tid)
    tasks_service.claim(conn, "T-A", "worker")
    tasks_service.claim(conn, "T-B", "worker")
    tasks_service.claim(conn, "T-C", "worker")
    assert tasks_service.get(conn, "T-C")["assignee"] == "worker"


def test_active_runs_consume_concurrency(conn):
    """活跃 run 才占并发额度：max_parallel=1 时，已有 run 的角色不能再 claim。"""
    roles_service.create(conn, slug="solo", display_name="Solo", definition={
        "runtime": {"id": "claude-code"},
        "concurrency": {"max_parallel": 1},
        "workspace": {"repos": []},
    })
    _task(conn, "T-RUN")
    _task(conn, "T-NEXT")
    run = runs_service.create_run(conn, "solo", "T-RUN")
    runs_service.set_status(conn, run["id"], "running",
                            from_statuses=("created",))
    with pytest.raises(ConflictError, match="concurrency limit"):
        tasks_service.claim(conn, "T-NEXT", "solo")


def test_queued_created_run_does_not_consume_concurrency(conn):
    """created 只是排队项，不能把它自己算进并发额度导致队列自锁。"""
    roles_service.create(conn, slug="queued", display_name="Queued", definition={
        "runtime": {"id": "claude-code"},
        "concurrency": {"max_parallel": 1},
        "workspace": {"repos": []},
    })
    _task(conn, "T-Q1")
    _task(conn, "T-Q2")
    runs_service.create_run(conn, "queued", "T-Q1")  # status=created
    tasks_service.claim(conn, "T-Q2", "queued")


def test_step_less_admission_leaves_a_slot_for_step_runs(conn, monkeypatch):
    """Background step-less admission reserves runtime capacity for steps."""
    from anvil import config
    from anvil.services import governance

    monkeypatch.setattr(config, "STEP_LESS_RESERVE_RUNTIME", 1)
    roles_service.create(conn, slug="bg", display_name="BG", definition={
        "runtime": {"id": "claude-code"},
        "concurrency": {"max_parallel": 4},
        "workspace": {"repos": []},
    })
    governance.set_setting(conn, "max_parallel_runtime", 2)
    _task(conn, "T-BG")
    run = runs_service.create_run(conn, "bg", "T-BG")
    runs_service.set_status(conn, run["id"], "running",
                            from_statuses=("created",))

    gate = governance.admission_gate(conn, None, "bg", surface="test")
    assert gate.allowed is False
    assert gate.facts["pool"] == "runtime"
    assert gate.facts["limit"] == 1
    assert gate.facts["current"] == 1

    # A workflow step under the same runtime may still use the reserved slot.
    governance.check_claim_allowed(conn, {}, "bg")


def test_assigned_roles_include_single_assignee(conn):
    """用 --assignee 创建/预分配的子任务，调度器也要能派发给该角色。"""
    from anvil.services import governance

    _task(conn, "T-CHILD")
    conn.execute("UPDATE tasks SET assignee='worker' WHERE id='T-CHILD'")
    conn.commit()
    assert governance._assigned_roles(conn, "T-CHILD") == ["worker"]


def test_claim_error_explains_exclusive_owner(conn):
    """被其他角色独占 claim 时，错误信息要给出 unclaim / team assignee 的解法。"""
    roles_service.create(conn, slug="other", display_name="Other", definition={
        "runtime": {"id": "claude-code"},
        "workspace": {"repos": []},
    })
    _task(conn, "T-OWN")
    tasks_service.claim(conn, "T-OWN", "worker")
    with pytest.raises(ConflictError, match="exclusively claimed by worker"):
        tasks_service.claim(conn, "T-OWN", "other")
