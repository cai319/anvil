"""调度器按 slice 检查 pending 决策（issue #28，scheduler 接缝）。

有 pending 决策的 slice：nudge / 重启自动恢复都不唤醒它的 run；
没有决策的兄弟 slice 继续被正常唤醒。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.scheduler import Scheduler
from anvil.services import slice_decisions
from anvil.services import workflow as wf_service
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


class _Orch:
    def __init__(self):
        self.pumped = []

    def pump(self, db_path, run_id, event, payload=None):
        self.pumped.append((run_id, event))


def _old(seconds: int = 3600) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _seed(conn, *, suspend_kind: str | None = None) -> dict:
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','in_progress',?,?)", (now, now))
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"},
        {"id": "S2", "title": "y", "role": "qa"},
    ]})
    started = _old()
    for sid, role, run_id in (("S1", "dev", "R1"), ("S2", "qa", "R2")):
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, "
            "step_id, started_at, suspend_kind) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, role, "T1", "suspended", wf["id"], sid, started,
             suspend_kind))
        conn.execute(
            "UPDATE workflow_steps SET status='running', run_id=?, started_at=? "
            "WHERE workflow_id=? AND step_id=?", (run_id, started, wf["id"], sid))
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES ('T1',?,'comment','{}',?)", (role, started))
    conn.commit()
    return {"workflow_id": wf["id"]}


def _pending(conn, wid: str, slice_id: str, role: str, run_id: str) -> str:
    item = slice_decisions.create(
        conn, task_id="T1", workflow_id=wid, execution_no=1, slice_id=slice_id,
        cycle_key=slice_id, loop_item_id=None, run_id=run_id, questions=[],
        actor=role)
    conn.commit()
    return item["id"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STEP_NUDGE_SECONDS", 60)
    monkeypatch.setattr(config, "STEP_MAX_NUDGES", 3)
    db_path = str(tmp_path / "t.db")
    conn = connect(db_path)
    seed = _seed(conn)
    orch = _Orch()
    return conn, Scheduler(db_path, orch), orch, seed


def test_nudge_skips_pending_slice_but_wakes_siblings(env):
    conn, sched, orch, seed = env
    _pending(conn, seed["workflow_id"], "S1", "dev", "R1")

    sched._nudge_stalled(conn)

    assert ("R1", "resume") not in orch.pumped
    assert ("R2", "resume") in orch.pumped
    row = conn.execute(
        "SELECT nudge_count FROM workflow_steps WHERE workflow_id=? AND step_id='S1'",
        (seed["workflow_id"],)).fetchone()
    assert row["nudge_count"] == 0


def test_restart_auto_resume_skips_pending_slice(env):
    conn, sched, orch, seed = env
    # 两个 run 都是 system_restart 挂起；只有 S1 有 pending 决策。
    conn.execute("UPDATE runs SET suspend_kind='system_restart'")
    conn.commit()
    _pending(conn, seed["workflow_id"], "S1", "dev", "R1")

    sched._resume_restarted_runs(conn)

    assert ("R1", "resume") not in orch.pumped
    assert ("R2", "resume") in orch.pumped
    r1 = conn.execute("SELECT recovery_count FROM runs WHERE id='R1'").fetchone()
    assert r1["recovery_count"] == 0
    r2 = conn.execute("SELECT recovery_count FROM runs WHERE id='R2'").fetchone()
    assert r2["recovery_count"] == 1
