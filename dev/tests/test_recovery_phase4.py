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


def test_outbox_retries_reviewer_handoff_after_runtime_capacity_returns(
        env, monkeypatch):
    """A busy runtime may outlast the entire delivery failure budget."""
    from anvil.services import findings, human_todos

    conn = env
    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "MENTION_DELIVERY_DEFER_SECONDS", 300)
    monkeypatch.setattr(config, "SCHEDULER_INTERVAL", 5)
    monkeypatch.setattr(config, "STEP_LESS_RESERVE_RUNTIME", 1)
    governance.update_limits(conn, max_parallel_runtime=4)
    tid = tasks_service.create(
        conn, title="handoff", assignee="pm", issue_board_enabled=True)["id"]
    findings.add_reviewers(conn, tid, ["dev"])
    _role(conn, "worker")
    for i, role in enumerate(("worker", "worker", "pm")):
        other = tasks_service.create(conn, title=f"work {i}", assignee=role)
        run = runs_service.create_run(conn, role, other["id"])
        assert runs_service.set_status(conn, run["id"], "running",
                                       from_statuses=("created",))

    sent = mentions.send(conn, task_id=tid, sender="pm", body="请提交复核结论",
                         mentions=["dev"])
    orch = _Orch()

    def tick(seconds):
        return mentions.process_due(
            conn, now=_iso(BASE + timedelta(seconds=seconds)),
            orchestrator=orch, db_path="db")

    def delivery():
        return conn.execute(
            "SELECT * FROM mention_deliveries WHERE activity_id=?",
            (sent["activity_id"],)).fetchone()

    original = delivery()["id"]
    reports = [tick(t) for t in (0, 300, 600, 900)]
    row = delivery()
    assert (row["state"], row["attempts"]) == ("pending", 0)
    assert all(r["deferred"] == 1 for r in reports)
    assert row["next_attempt_at"] == _iso(BASE + timedelta(seconds=905))
    assert f"runtime {RT} concurrency limit 3 reached" in row["last_error"]
    assert human_todos.list_open(conn, kinds=["l3_ops"]) == []
    assert not orch.calls
    assert not conn.execute("SELECT 1 FROM runs WHERE task_id=?", (tid,)).fetchone()

    # Suspending an occupant releases a slot without changing the runtime cap.
    assert runs_service.set_status(conn, run["id"], "suspended",
                                   suspend_kind=runs_service.SUSPEND_IDLE,
                                   from_statuses=("running",))
    assert tick(904)["attempted"] == 0
    assert tick(905)["woken"] == 1
    assert tick(1500)["attempted"] == 0
    row = delivery()
    assert (row["id"], row["state"], row["attempts"]) == (original, "woken", 1)
    assert row["last_error"] is None and row["next_attempt_at"] is None
    [review] = conn.execute("SELECT * FROM runs WHERE task_id=?", (tid,)).fetchall()
    assert review["role_slug"] == "dev" and review["prompt"].startswith("[anvil:findings]")
    assert "请提交复核结论" in review["prompt"]
    assert orch.calls == [(review["id"], "wake")]

    # Repeated attempts share a routing audit, identical new messages do not.
    again = mentions.send(conn, task_id=tid, sender="pm", body="请提交复核结论",
                          mentions=["dev"])
    second = conn.execute(
        "SELECT id FROM mention_deliveries WHERE activity_id=?",
        (again["activity_id"],)).fetchone()["id"]
    assert tick(1505)["attempted"] == 1
    assert [r[0] for r in conn.execute(
        "SELECT json_extract(payload_json, '$.delivery_id') FROM audit "
        "WHERE task_id=? AND action='context.routing' ORDER BY id",
        (tid,))] == [original, second]


def test_outbox_dispatch_waits_for_system_slot_without_reply_fallback(
        env, monkeypatch):
    from anvil.services import context_router

    conn = env
    monkeypatch.setattr(context_router, "route", lambda *a, **kw: {"mode": "dispatch"})
    governance.update_limits(conn, max_parallel_system=1)
    busy = tasks_service.create(conn, title="busy", assignee="pm")
    run = runs_service.create_run(conn, "pm", busy["id"])
    task = tasks_service.create(conn, title="dispatch", assignee="dev")
    mentions.send(conn, task_id=task["id"], sender="human", body="独立处理",
                  mentions=["dev"])
    orch = _Orch()
    report = mentions.process_due(conn, now=_iso(BASE), orchestrator=orch)
    assert report["deferred"] == 1 and not orch.calls
    assert not conn.execute("SELECT 1 FROM task_dispatches").fetchone()
    assert not conn.execute("SELECT 1 FROM runs WHERE role_slug='dev'").fetchone()
    assert runs_service.set_status(conn, run["id"], "abandoned",
                                   from_statuses=("created",))
    due = conn.execute("SELECT next_attempt_at FROM mention_deliveries").fetchone()[0]
    assert mentions.process_due(conn, now=due, orchestrator=orch)["woken"] == 1
    [child] = conn.execute("SELECT id, origin FROM runs WHERE role_slug='dev'").fetchall()
    assert child["origin"] == "dispatch"
    assert orch.calls == [(child["id"], "wake")]


@pytest.mark.parametrize("limit", [0, 1])
def test_outbox_only_defers_positive_role_capacity(env, monkeypatch, limit):
    conn = env
    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 2)
    _role(conn, "reviewer", max_parallel=limit)
    task = tasks_service.create(conn, title="handoff", assignee="reviewer")
    other = tasks_service.create(conn, title="busy", assignee="reviewer")
    busy = runs_service.create_run(conn, "reviewer", other["id"])
    assert runs_service.set_status(conn, busy["id"], "running", from_statuses=("created",))
    mentions.send(conn, task_id=task["id"], sender="pm", body="请处理",
                  mentions=["reviewer"])
    governance.set_freeze(conn, True)
    assert mentions.process_due(conn, now=_iso(BASE))["retried"] == 1
    governance.set_freeze(conn, False)
    due = conn.execute("SELECT next_attempt_at FROM mention_deliveries").fetchone()[0]
    report = mentions.process_due(conn, now=due, orchestrator=_Orch())
    row = conn.execute("SELECT state, attempts FROM mention_deliveries").fetchone()
    if limit:
        assert report["deferred"] == 1
        assert tuple(row) == ("notified", 1)
    else:
        assert report["undeliverable"] == 1
        assert tuple(row) == ("undeliverable", 2)


@pytest.mark.parametrize("status", ["done", "closed"])
def test_outbox_drops_waiting_mention_if_task_finishes(env, status):
    conn = env
    governance.update_limits(conn, max_parallel_runtime=1)
    busy = tasks_service.create(conn, title="busy", assignee="pm")
    run = runs_service.create_run(conn, "pm", busy["id"])
    tid = tasks_service.create(conn, title="handoff", assignee="dev")["id"]
    mentions.send(conn, task_id=tid, sender="pm", body="请处理", mentions=["dev"])
    orch = _Orch()
    assert mentions.process_due(conn, orchestrator=orch)["deferred"] == 1
    due = conn.execute("SELECT next_attempt_at FROM mention_deliveries").fetchone()[0]

    assert tasks_service.transition_task(conn, tid, status, from_statuses=("todo",))
    assert runs_service.set_status(conn, run["id"], "abandoned",
                                   from_statuses=("created",))
    assert mentions.process_due(conn, now=due, orchestrator=orch).get("suppressed") == 1
    row = conn.execute("SELECT state, attempts FROM mention_deliveries").fetchone()
    assert tuple(row) == ("suppressed", 0)
    assert not orch.calls
    assert not conn.execute("SELECT 1 FROM runs WHERE task_id=?", (tid,)).fetchone()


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


@pytest.mark.parametrize("board", [False, True])
def test_communication_uses_a_free_slot_when_steps_already_occupy_the_reserve(
        env, monkeypatch, board):
    from anvil.services import findings

    conn = env
    monkeypatch.setattr(config, "STEP_LESS_RESERVE_RUNTIME", 1)
    monkeypatch.setattr(config, "STEP_LESS_RESERVE_SYSTEM", 1)
    governance.update_limits(conn, max_parallel_runtime=4, max_parallel_system=4)
    _role(conn, "worker", max_parallel=4)
    for i in range(3):
        work = tasks_service.create(conn, title=f"work {i}", assignee="worker")
        runs_service.create_run(conn, "worker", work["id"], step_id=f"S{i}")
    tid = tasks_service.create(conn, title="review", assignee="pm",
                               assignees=["pm", "dev"], issue_board_enabled=board)["id"]
    if board:
        findings.add_reviewers(conn, tid, ["dev"])
    # Normal dispatch must still respect the step reserve.
    gate = governance.admission_gate(conn, _task_row(conn, tid), "dev",
                                     surface="mention.dispatch")
    assert not gate.allowed and gate.facts["limit"] == 3
    orch = _Orch()
    mentions.send(conn, task_id=tid, sender="pm", body="移交结果", mentions=["dev"])
    assert mentions.process_due(conn, orchestrator=orch)["woken"] == 1
    assert len(orch.calls) == 1
    other = tasks_service.create(conn, title="next", assignee="pm")
    mentions.send(conn, task_id=other["id"], sender="dev", body="确认", mentions=["pm"])
    assert mentions.process_due(conn, orchestrator=orch)["deferred"] == 1
    assert len(orch.calls) == 1


def test_reserved_capacity_supports_six_steps_and_two_handoffs(env):
    conn = env
    governance.update_limits(conn, max_parallel_runtime=8, max_parallel_system=9,
                             communication_reserve=2)
    _role(conn, "worker", max_parallel=10)
    orch = _Orch()
    for i in range(6):
        work = tasks_service.create(conn, title=f"work {i}", assignee="worker")
        governance.check_claim_allowed(conn, work, "worker")
        runs_service.create_run(conn, "worker", work["id"], step_id=f"S{i}")
    with pytest.raises(governance.ClaimDenied) as full:
        governance.check_claim_allowed(conn, {}, "worker")
    assert full.value.facts["limit"] == 6
    with pytest.raises(governance.ClaimDenied) as invalid:
        governance.check_claim_allowed(conn, {}, "worker", work_class="communication")
    assert invalid.value.facts["pool"] == "invalid"
    _role(conn, "reviewer")
    for i, recipient in enumerate(("dev", "reviewer", "dev")):
        dest = tasks_service.create(conn, title=f"review {i}", assignee=recipient)
        mentions.send(conn, task_id=dest["id"], sender="pm", body="核对",
                      mentions=[recipient])
    report = mentions.process_due(conn, orchestrator=orch)
    assert (report["woken"], report["deferred"]) == (2, 1)
    assert len(orch.calls) == 2
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 8
    governance.check_claim_allowed(conn, {}, "worker", work_class="closeout")


def test_mention_resume_reserves_the_last_slot_before_pump(env):
    conn = env
    governance.update_limits(conn, max_parallel_runtime=1, max_parallel_system=1)
    for role in ("pm", "dev"):
        task = tasks_service.create(conn, title=role, assignee=role)
        run = runs_service.create_run(conn, role, task["id"])
        assert runs_service.set_status(conn, run["id"], "suspended",
                                       suspend_kind=runs_service.SUSPEND_IDLE,
                                       from_statuses=("created",))
        if role == "pm":
            first, first_run = task, run

    class InterleavingPump(_Orch):
        def pump(self, db_path, run_id, event, payload=None):
            super().pump(db_path, run_id, event, payload)
            if run_id == first_run["id"]:
                mention_wake.wake_mentioned_role(
                    conn, self, "db", task, "dev", "并发请求", "human", None,
                    outcome=second)
            return False

    second = {}
    orch = InterleavingPump()
    result = mention_wake.wake_mentioned_role(
        conn, orch, "db", first, "pm", "继续", "human", None)
    assert orch.calls == [(first_run["id"], "resume")]
    assert second["facts"]["pool"] == "runtime"
    assert not result
    # A rejected pump must give the slot back and preserve the original wait.
    current = runs_service.get_run(conn, first_run["id"])
    assert (current["status"], current["suspend_kind"]) == ("suspended", "idle")
    assert mention_wake.wake_mentioned_role(
        conn, _Orch(), "db", task, "dev", "重试", "human", None)


@pytest.mark.parametrize("transfer", ["queued", "running"])
def test_resume_capacity_transferred_to_active_delivery(env, transfer):
    from anvil.services import run_delivery

    conn = env
    governance.update_limits(conn, max_parallel_runtime=1)
    task = tasks_service.create(conn, title="handoff", assignee="dev")
    run = runs_service.create_run(conn, "dev", task["id"])
    assert runs_service.set_status(conn, run["id"], "suspended",
                                   suspend_kind=runs_service.SUSPEND_IDLE,
                                   from_statuses=("created",))

    class Owner(_Orch):
        def pump(self, db_path, run_id, event, payload=None):
            super().pump(db_path, run_id, event, payload)
            if transfer == "queued":
                run_delivery.enqueue(conn, run_id)
            else:
                runs_service.set_status(conn, run_id, "running",
                                        from_statuses=("projecting",))

    orch = Owner()
    assert mention_wake.wake_mentioned_role(
        conn, orch, "db", task, "dev", "继续", "human", None)
    assert orch.calls == [(run["id"], "resume")]
    expected = "projecting" if transfer == "queued" else "running"
    assert runs_service.get_run(conn, run["id"])["status"] == expected
    with pytest.raises(governance.ClaimDenied) as full:
        governance.check_claim_allowed(conn, {}, "pm")
    assert full.value.facts["pool"] == "runtime"
