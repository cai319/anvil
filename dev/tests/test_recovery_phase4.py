"""Recovery plan Phase 4 + Phase 1/2 leftovers (f8bf126f diagnosis).

Covers:
* bounded context handoff helpers in warm Context V2 packets (assembler and
  public context packet);
* mention delivery outbox deferral while target run is submitted/reviewing;
* non-human mentions cannot bypass a suspended run's stable human-wait anchor.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_assembler, context_packet
from anvil.services import governance
from anvil.services import mention_wake
from anvil.services import mentions
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as workflow_service
from anvil.util import now_iso

RT = "rt-recovery-p4"
BASE = datetime(2026, 2, 1, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


class _Orch:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def pump(self, db_path, run_id, event, payload=None):
        self.calls.append((run_id, event))

    def resume_review(self, *a, **kw):
        return False


def _role(conn, slug: str, *, max_parallel: int = 2) -> None:
    roles_service.create(conn, slug=slug, display_name=slug.upper(), definition={
        "runtime": {"id": RT},
        "concurrency": {"max_parallel": max_parallel},
        "workspace": {"repos": []},
    })


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", False)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "recovery-p4.db"))
    _role(conn, "dev")
    _role(conn, "pm")
    yield conn
    conn.close()


def _task_row(conn, tid: str) -> dict:
    return dict(conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())


def _wf_row(conn, wid: str) -> dict:
    return dict(conn.execute("SELECT * FROM workflows WHERE id=?", (wid,)).fetchone())


# --- warm packet builders carry handoff once -------------------------------


def test_assembler_warm_packet_includes_handoff_without_baseline(env):
    conn = env
    task = tasks_service.create(conn, title="handoff task")
    text = context_assembler.build_wake_packet(
        conn, run_id=None, role="dev", task_id=task["id"], stage="task",
        warm=True, wake_note="WAKE",
        handoff="## 你离开任务期间的新进展\nHANDOFFUNIQUE\n").render()
    assert "HANDOFFUNIQUE" in text
    assert text.count("## 你离开任务期间的新进展") == 1
    # warm 增量包不带协议/完整时间线，仅追加 handoff 区块。
    assert "PLANNING_PROTOCOL" not in text


def test_context_packet_warm_packet_includes_handoff(env):
    conn = env
    task = tasks_service.create(conn, title="handoff packet")
    packet = context_packet.build_context_packet(
        conn, task_id=task["id"], role_slug="dev", stage="reply", warm=True,
        wake_note="WAKE",
        handoff="## 你离开任务期间的新进展\nCTXHANDOFFUNIQUE\n")
    text = packet.render()
    assert "CTXHANDOFFUNIQUE" in text
    assert packet.warm is True
    assert [b["name"] for b in packet.blocks if b.get("name")] .count("handoff") == 1


# --- mention outbox deferral while target is in review ---------------------


def test_wake_mention_on_reviewing_run_is_deferred_not_blocked(env):
    conn = env
    tid = tasks_service.create(conn, title="review task", assignee="dev")["id"]
    wid = workflow_service.create_workflow(
        conn, tid, {"steps": [{"id": "S1", "title": "x", "role": "dev"}]})["id"]
    run = runs_service.create_run(
        conn, "dev", tid, stage="reply", origin="mention")
    assert runs_service.set_status(conn, run["id"], "running",
                                  from_statuses=("created",))
    assert runs_service.set_status(conn, run["id"], "submitted",
                                  from_statuses=("running",))
    orch = _Orch()
    outcome: dict = {}
    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, tid), "dev", "请处理",
        "human", _wf_row(conn, wid), outcome=outcome)
    assert woke is False
    assert outcome.get("status") == "deferred"
    assert outcome.get("reason") == "target_in_review"
    assert outcome.get("run_id") == run["id"]
    assert orch.calls == []
    # 不创建新 run，也不再走 blocked 审计。
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id=?", (tid,)).fetchone()["n"] == 1


def test_outbox_defers_reviewing_target_without_consuming_attempts_or_l3(
        env, monkeypatch):
    conn = env
    from anvil.services import human_todos

    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "MENTION_DELIVERY_BACKOFF", (30, 120, 600))
    monkeypatch.setattr(config, "MENTION_DELIVERY_DEFER_SECONDS", 120)
    task = tasks_service.create(conn, title="outbox task", assignee="dev")
    run = runs_service.create_run(conn, "dev", task["id"])
    assert runs_service.set_status(conn, run["id"], "running",
                                  from_statuses=("created",))
    assert runs_service.set_status(conn, run["id"], "reviewing",
                                  from_statuses=("running",))
    result = mentions.send(
        conn, task_id=task["id"], sender="pm", body="请处理", mentions=["dev"])
    delivery_id = result["activity_id"]

    report = mentions.process_due(conn, now=_iso(BASE), orchestrator=_Orch(),
                                  db_path="db")
    assert report.get("deferred") == 1
    assert report["undeliverable"] == 0
    row = conn.execute(
        "SELECT * FROM mention_deliveries WHERE activity_id=?",
        (delivery_id,)).fetchone()
    assert row["state"] == "pending"
    assert int(row["attempts"] or 0) == 0
    assert row["next_attempt_at"] == _iso(BASE + timedelta(seconds=120))
    assert human_todos.list_open(conn, kinds=["l3_ops"]) == []

    # Still reviewing: deferred again, still no retry budget consumed.
    report2 = mentions.process_due(
        conn, now=_iso(BASE + timedelta(seconds=121)), orchestrator=_Orch(),
        db_path="db")
    assert report2.get("deferred") == 1
    row = conn.execute(
        "SELECT * FROM mention_deliveries WHERE activity_id=?",
        (delivery_id,)).fetchone()
    assert int(row["attempts"] or 0) == 0
    assert row["state"] == "pending"
    assert human_todos.list_open(conn, kinds=["l3_ops"]) == []

    # Target becomes free: the deferred delivery is woken on the next retry.
    assert runs_service.set_status(conn, run["id"], "suspended",
                                  suspend_kind=runs_service.SUSPEND_IDLE,
                                  from_statuses=("reviewing",))
    orch = _Orch()
    report3 = mentions.process_due(
        conn, now=_iso(BASE + timedelta(seconds=242)), orchestrator=orch,
        db_path="db")
    assert report3["woken"] == 1
    row = conn.execute(
        "SELECT * FROM mention_deliveries WHERE activity_id=?",
        (delivery_id,)).fetchone()
    assert row["state"] == "woken"
    assert orch.calls == [(run["id"], "resume")]
    assert human_todos.list_open(conn, kinds=["l3_ops"]) == []


# --- non-human mention cannot bypass stable human wait ---------------------


def _waiting_run(env) -> tuple[str, str]:
    conn = env
    tid = tasks_service.create(conn, title="human wait", assignee="dev")["id"]
    run = runs_service.create_run(
        conn, "dev", tid, stage="reply", origin="mention")
    assert runs_service.set_status(conn, run["id"], "running",
                                  from_statuses=("created",))
    assert runs_service.set_status(
        conn, run["id"], "suspended",
        suspend_kind=runs_service.SUSPEND_WAITING_HUMAN,
        from_statuses=("running",))
    tasks_service.mention(
        conn, tid, "dev", "human", "请确认是否继续", need_reply=True,
        park=True, run_id=run["id"])
    conn.commit()
    assert tasks_service.waiting_for_human(conn, tid, "dev") is True
    return tid, run["id"]


def test_non_human_mention_queues_note_and_keeps_human_wait(env):
    conn = env
    tid, run_id = _waiting_run(env)
    orch = _Orch()
    outcome: dict = {}
    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, tid), "dev", "补充一条线索",
        "pm", None, outcome=outcome)
    assert woke is True
    assert orch.calls == []
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "suspended"
    assert "补充一条线索" in (row["wake_note"] or "")
    assert tasks_service.waiting_for_human(conn, tid, "dev") is True


def test_human_mention_still_resumes_suspended_waiting_run(env):
    conn = env
    tid, run_id = _waiting_run(env)
    orch = _Orch()
    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, tid), "dev", "同意，请继续",
        "human", None)
    assert woke is True
    assert orch.calls == [(run_id, "resume")]
