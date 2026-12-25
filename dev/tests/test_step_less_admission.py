"""#431/#432: deep step-less admission/wake module and entry migration.

The module owns transactional admission, one non-terminal run per
``(task, role, stage)`` (queued/suspended included), reply slot binding/audit,
outcome recording and pump/backoff result handling. Tests exercise the public
service seams: ``admit_and_wake`` plus mention_wake, scheduler wake and
``governance._wake``.
"""
from __future__ import annotations

import json
import threading

import pytest

from anvil import config
from anvil.db import connect, open_conn
from anvil.services import governance
from anvil.services import mention_wake
from anvil.services import reminders
from anvil.services import replies
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import step_less_admission
from anvil.services import tasks as tasks_service
from anvil.services import wake as wake_service
from anvil.services import workflow as workflow_service
from anvil.util import now_iso


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    from anvil.services import daemon as daemon_service
    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    conn = connect(str(tmp_path / "admission.db"))
    roles_service.create(conn, slug="dev", display_name="Dev", definition={
        "runtime": {"id": "claude-code"},
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": []},
    })
    yield conn
    conn.close()


def _task(conn, tid: str = "T-ADM", **kw):
    kw.setdefault("title", tid)
    kw.setdefault("created_by", "human")
    return tasks_service.create(conn, id=tid, **kw)


def _task_runs(conn, tid: str, role: str = "dev") -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM runs WHERE task_id=? AND role_slug=? ORDER BY rowid",
        (tid, role)).fetchall()]


def test_admit_and_wake_creates_step_less_run_and_records_outcome(env):
    conn = env
    _task(conn)

    outcome = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-ADM", role_slug="dev", stage="reply",
            surface="test", origin="mention", prompt="hello",
        ),
    )

    assert outcome.status == "created"
    assert outcome.allowed is True
    assert outcome.reused is False
    assert outcome.run is not None
    assert outcome.run_id == outcome.run["id"]
    assert outcome.run["status"] == "created"
    assert outcome.run["stage"] == "reply"
    assert outcome.run["prompt"] == "hello"
    assert outcome.run["origin"] == "mention"
    assert len(_task_runs(conn, "T-ADM")) == 1


def test_admit_and_wake_reuses_queued_run_and_coalesces_wake_note(env):
    conn = env
    _task(conn, "T-REUSE")
    first = step_less_admission.admit_and_wake(
        conn, task_id="T-REUSE", role_slug="dev", stage="reply",
        surface="test", prompt="first",
    )
    assert first.status == "created"

    second = step_less_admission.admit_and_wake(
        conn, task_id="T-REUSE", role_slug="dev", stage="reply",
        surface="test", prompt="second", wake_note="merged note",
    )
    assert second.status == "coalesced"
    assert second.allowed is True
    assert second.reused is True
    assert second.run_id == first.run_id
    assert "merged note" in (second.run["wake_note"] or "")

    third = step_less_admission.admit_and_wake(
        conn, task_id="T-REUSE", role_slug="dev", stage="reply",
        surface="test", prompt="third",
    )
    assert third.status == "reused"
    assert third.run_id == first.run_id
    assert len(_task_runs(conn, "T-REUSE")) == 1


@pytest.mark.parametrize("parked_status", ["created", "suspended"])
def test_admit_and_wake_reuses_existing_nonterminal_run(env, parked_status):
    conn = env
    tid = f"T-{parked_status.upper()}"
    _task(conn, tid)
    first = step_less_admission.admit_and_wake(
        conn, task_id=tid, role_slug="dev", stage="reply",
        surface="test", prompt="first",
    )
    if parked_status != "created":
        assert runs_service.set_status(
            conn, first.run_id, parked_status,
            suspend_kind=runs_service.SUSPEND_IDLE,
            from_statuses=("created",))
        conn.commit()

    reused = step_less_admission.admit_and_wake(
        conn, task_id=tid, role_slug="dev", stage="reply",
        surface="test", prompt="again",
    )
    assert reused.status == "reused"
    assert reused.allowed is True
    assert reused.reused is True
    assert reused.run_id == first.run_id
    rows = _task_runs(conn, tid)
    assert len(rows) == 1
    assert rows[0]["id"] == first.run_id
    assert rows[0]["status"] == parked_status


def test_blocked_admission_persists_reason_and_audit(env):
    conn = env
    _task(conn, "T-BLK")
    governance.set_freeze(conn, True)

    outcome = step_less_admission.admit_and_wake(
        conn, task_id="T-BLK", role_slug="dev", stage="reply",
        surface="test.blocked", prompt="hello",
    )

    assert outcome.status == "blocked"
    assert outcome.allowed is False
    assert outcome.outcome == "blocked"
    assert outcome.blocked_by == "governance"
    assert "freeze" in (outcome.reason or "")
    assert _task_runs(conn, "T-BLK") == []
    row = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-BLK' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None
    import json
    payload = json.loads(row["payload_json"])
    assert "freeze" in payload["reason"]
    assert payload["surface"] == "test.blocked"


def test_deferred_outcome_is_distinguishable():
    outcome = step_less_admission.AdmissionOutcome.deferred(
        "target_waiting_human", run_id="R-1")
    assert outcome.status == "deferred"
    assert outcome.allowed is False
    assert outcome.reason == "target_waiting_human"
    assert outcome.run_id == "R-1"


def _spy_admit_and_wake(monkeypatch):
    calls: list = []
    original = step_less_admission.admit_and_wake

    def spy(conn, request=None, **kwargs):
        calls.append(request)
        return original(conn, request, **kwargs)

    monkeypatch.setattr(step_less_admission, "admit_and_wake", spy)
    return calls


def test_replies_create_reply_run_goes_through_admit_and_wake(env, monkeypatch):
    conn = env
    _task(conn, "T-REPLY-ADM", assignee="dev")
    calls = _spy_admit_and_wake(monkeypatch)

    result = replies.create_reply_run(
        conn, task_id="T-REPLY-ADM", target_role="dev", reply_scope="task",
        source_address={"task_id": "T-REPLY-ADM", "stage": "reply"},
        target_address={"task_id": "T-REPLY-ADM"}, message="hello",
        allow_temporary=True)

    assert len(calls) == 1
    request = calls[0]
    assert request.task_id == "T-REPLY-ADM"
    assert request.role_slug == "dev"
    assert request.stage == "reply"
    assert request.surface == "reply.create"
    assert request.wake_note == "hello"
    assert request.reply is not None
    assert request.reply.reply_scope == "task"
    assert result["run"]["run_kind"] == "reply"
    assert result["queued"] is False
    assert result["temporary"] is True


def test_replies_binds_slot_and_audits_once_per_admission(env, monkeypatch):
    conn = env
    _task(conn, "T-REPLY-SLOT", assignee="dev")
    _spy_admit_and_wake(monkeypatch)

    replies.create_reply_run(
        conn, task_id="T-REPLY-SLOT", target_role="dev", reply_scope="task",
        source_address={"task_id": "T-REPLY-SLOT", "stage": "reply"},
        target_address={"task_id": "T-REPLY-SLOT"}, message="once",
        allow_temporary=True)

    reply_slots = conn.execute(
        "SELECT COUNT(*) AS n FROM context_slots WHERE task_id='T-REPLY-SLOT' "
        "AND role_slug='dev' AND scope='reply'").fetchone()["n"]
    audits = conn.execute(
        "SELECT COUNT(*) AS n FROM audit WHERE task_id='T-REPLY-SLOT' "
        "AND action='context.reply_slot_resolved'").fetchone()["n"]
    assert reply_slots == 1
    assert audits == 1
    assert not hasattr(replies, "_admit_reply_run")
    assert not hasattr(replies, "_create_run")


def test_replies_create_reply_run_preserves_caller_transaction(env, monkeypatch):
    conn = env
    _task(conn, "T-REPLY-TX", assignee="dev")
    _spy_admit_and_wake(monkeypatch)
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
        ("caller_tx_marker", "1", now_iso()))
    assert conn.in_transaction

    result = replies.create_reply_run(
        conn, task_id="T-REPLY-TX", target_role="dev", reply_scope="task",
        source_address={"task_id": "T-REPLY-TX", "stage": "reply"},
        target_address={"task_id": "T-REPLY-TX"}, message="tx",
        allow_temporary=True)

    assert result["run"]["id"]
    assert conn.in_transaction
    conn.rollback()
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T-REPLY-TX'"
    ).fetchone()["n"] == 0


def test_reminders_create_reminder_run_goes_through_admit_and_wake(
        env, monkeypatch):
    conn = env
    calls = _spy_admit_and_wake(monkeypatch)

    run = reminders.create_reminder_run(conn, "dev", "standup")

    assert len(calls) == 1
    request = calls[0]
    assert request.task_id is None
    assert request.role_slug == "dev"
    assert request.surface == "reminder"
    assert request.prompt == "standup"
    assert request.completion_policy == "turn"
    assert request.aux_context is True
    assert run["id"]
    assert run["completion_policy"] == "turn"
    wake = conn.execute(
        "SELECT role_slug FROM reminder_wakes WHERE run_id=?",
        (run["id"],)).fetchone()
    assert wake is not None and wake["role_slug"] == "dev"


def test_reminders_blocked_run_raises_claim_denied_with_audit(env, monkeypatch):
    conn = env
    _spy_admit_and_wake(monkeypatch)
    governance.set_freeze(conn, True)

    with pytest.raises(governance.ClaimDenied) as raised:
        reminders.create_reminder_run(conn, "dev", "standup")

    assert "freeze" in str(raised.value)
    assert raised.value.facts["pool"] == "freeze"
    assert conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"] == 0
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE role_slug='dev' "
        "AND task_id IS NULL AND action='dispatch.suppressed' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    assert "freeze" in audit["payload_json"]


def test_governance_admit_step_less_run_delegates_with_legacy_shape(
        env, monkeypatch):
    conn = env
    task = _task(conn, "T-LEGACY")
    calls = _spy_admit_and_wake(monkeypatch)

    result = governance.admit_step_less_run(
        conn, task=task, role="dev", stage="reply",
        surface="legacy.test",
        create=lambda: runs_service.create_run(
            conn, "dev", "T-LEGACY", stage="reply", commit=False),
    )

    assert len(calls) == 1
    assert calls[0].create_override is not None
    assert result.allowed is True
    assert result.outcome == governance.ADMISSION_ALLOWED
    assert result.run is not None
    assert result.run_id == result.run["id"]

    reused = governance.admit_step_less_run(
        conn, task=task, role="dev", stage="reply", surface="legacy.test",
        create=lambda: pytest.fail("must not create a duplicate run"),
    )
    assert reused.reused is True
    assert reused.outcome == governance.ADMISSION_REUSED
    assert reused.run_id == result.run_id
    assert len(calls) == 2


def test_replies_blocked_persists_audit_and_raises_reply_blocked(env):
    conn = env
    _task(conn, "T-REPLY-BLK", assignee="dev")
    governance.set_freeze(conn, True)

    with pytest.raises(replies.ReplyBlocked) as raised:
        replies.create_reply_run(
            conn, task_id="T-REPLY-BLK", target_role="dev",
            reply_scope="task",
            source_address={"task_id": "T-REPLY-BLK", "stage": "reply"},
            target_address={"task_id": "T-REPLY-BLK"}, message="blocked",
            allow_temporary=True)

    assert "freeze" in str(raised.value)
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE task_id='T-REPLY-BLK'"
    ).fetchone()["n"] == 0
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-REPLY-BLK' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    assert "freeze" in audit["payload_json"]


def test_concurrent_admission_creates_only_one_nonterminal_run(env):
    conn = env
    _task(conn, "T-CONC")
    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]
    barrier = threading.Barrier(2)
    outcomes: list = [None, None]
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        c = open_conn(db_path)
        try:
            barrier.wait(timeout=5)
            outcomes[index] = step_less_admission.admit_and_wake(
                c,
                task_id="T-CONC", role_slug="dev", stage="reply",
                surface="test.concurrent", prompt=f"p{index}",
                wake_note=f"note-{index}",
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors
    assert all(outcome is not None for outcome in outcomes)
    statuses = sorted(outcome.status for outcome in outcomes)
    assert statuses == ["coalesced", "created"]
    assert len({outcome.run_id for outcome in outcomes}) == 1
    rows = _task_runs(conn, "T-CONC")
    assert len(rows) == 1
    assert rows[0]["id"] == outcomes[0].run_id
    assert rows[0]["status"] == "created"



# ---------------------------------------------------------------------------
# #432: pump/backoff, existing-run admission and outcome sink
# ---------------------------------------------------------------------------


class _PumpOrch:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail = fail

    def pump(self, db_path, run_id, event, payload=None):
        if self.fail:
            raise RuntimeError("pump failed")
        self.calls.append((run_id, event))


def _task_row(conn, tid: str) -> dict:
    return dict(conn.execute(
        "SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())


def _wf(conn, tid: str, role: str = "dev") -> dict:
    return workflow_service.create_workflow(
        conn, tid, {"steps": [{"id": "S1", "title": "slice", "role": role}]})


def _wf_row(conn, wid: str) -> dict:
    return dict(conn.execute(
        "SELECT * FROM workflows WHERE id=?", (wid,)).fetchone())


def test_admit_and_wake_pumps_created_run_and_records_sink(env):
    conn = env
    _task(conn, "T-PUMP")
    pumped: list = []
    sink: dict = {}

    outcome = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-PUMP", role_slug="dev", stage="reply",
            surface="test.pump", prompt="p", wake_note="note body",
            wake_note_on_create=True,
            pump=lambda run, event: pumped.append((run["id"], event)),
            outcome_sink=sink,
        ),
    )

    assert outcome.status == "created"
    assert outcome.pumped is True
    assert outcome.pump_failed is False
    assert pumped == [(outcome.run_id, "wake")]
    assert "note body" in (outcome.run["wake_note"] or "")
    assert sink == {
        "status": "created", "run_id": outcome.run_id, "reused": False}


def test_admit_and_wake_pump_failure_records_backoff_outcome(env):
    conn = env
    _task(conn, "T-PFAIL")
    failed: list = []
    sink: dict = {}

    def _pump(run, event):
        raise RuntimeError("boom")

    outcome = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-PFAIL", role_slug="dev", stage="reply",
            surface="test.pump.fail", prompt="p", pump=_pump,
            on_pump_failed=lambda run, out, exc: failed.append(
                (run["id"], str(exc), out.backoff)),
            outcome_sink=sink,
        ),
    )

    assert outcome.status == "created"
    assert outcome.pumped is False
    assert outcome.pump_failed is True
    assert outcome.backoff is True
    assert "boom" in (outcome.pump_error or "")
    assert failed == [(outcome.run_id, "boom", True)]
    assert sink["status"] == "pump_failed"
    assert sink["backoff"] is True
    assert len(_task_runs(conn, "T-PFAIL")) == 1


def test_admit_and_wake_gates_existing_run_and_pumps_resume(env):
    conn = env
    _task(conn, "T-EXIST")
    first = step_less_admission.admit_and_wake(
        conn, task_id="T-EXIST", role_slug="dev", stage="reply",
        surface="test", prompt="first",
    )
    assert runs_service.set_status(
        conn, first.run_id, "suspended",
        suspend_kind=runs_service.SUSPEND_IDLE, from_statuses=("created",))
    conn.commit()
    existing = runs_service.get_run(conn, first.run_id)

    sink: dict = {}
    governance.set_freeze(conn, True)
    blocked = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-EXIST", role_slug="dev", existing_run=existing,
            gate_existing=True, surface="test.resume", outcome_sink=sink,
        ),
    )
    assert blocked.status == "blocked"
    assert blocked.run_id == first.run_id
    assert sink["status"] == "blocked"
    assert sink["run_id"] == first.run_id
    assert "freeze" in (sink["reason"] or "")
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-EXIST' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    assert "freeze" in json.loads(audit["payload_json"])["reason"]

    governance.set_freeze(conn, False)
    pumped: list = []
    resumed = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-EXIST", role_slug="dev", existing_run=existing,
            gate_existing=True, surface="test.resume", wake_note="again",
            pump=lambda run, event: pumped.append((run["id"], event)),
            pump_event="resume", outcome_sink=sink,
        ),
    )
    assert resumed.status == "coalesced"
    assert resumed.reused is True
    assert pumped == [(first.run_id, "resume")]
    assert sink["status"] == "reused"
    assert sink["run_id"] == first.run_id
    assert len(_task_runs(conn, "T-EXIST")) == 1


def test_admit_and_wake_deferred_reason_appends_note_and_records_sink(env):
    conn = env
    _task(conn, "T-DEFER")
    run = runs_service.create_run(conn, "dev", "T-DEFER", stage="reply")
    sink: dict = {}

    outcome = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-DEFER", role_slug="dev", existing_run=run,
            deferred_reason="target_waiting_human",
            wake_note="queued for human", outcome_sink=sink,
        ),
    )

    assert outcome.status == "deferred"
    assert outcome.reason == "target_waiting_human"
    assert outcome.run_id == run["id"]
    assert outcome.allowed is False
    assert sink == {
        "status": "deferred", "reason": "target_waiting_human",
        "run_id": run["id"]}
    row = conn.execute(
        "SELECT wake_note FROM runs WHERE id=?", (run["id"],)).fetchone()
    assert "queued for human" in (row["wake_note"] or "")


def test_mention_wake_creation_goes_through_admit_and_wake(env, monkeypatch):
    conn = env
    _task(conn, "T-MCREATE", assignee="dev")
    wf = _wf(conn, "T-MCREATE")
    calls = _spy_admit_and_wake(monkeypatch)
    orch = _PumpOrch()
    outcome: dict = {}

    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MCREATE"), "dev", "请处理",
        "human", _wf_row(conn, wf["id"]), outcome=outcome)

    assert woke is True
    assert len(calls) == 1
    request = calls[0]
    assert request.surface == "mention.reply"
    assert request.task_id == "T-MCREATE"
    assert request.role_slug == "dev"
    assert request.stage == "reply"
    assert "请处理" in (request.wake_note or "")
    assert request.reply is not None
    assert request.reply.reply_scope == "mention"
    assert request.outcome_sink is outcome
    runs = _task_runs(conn, "T-MCREATE")
    assert len(runs) == 1
    assert runs[0]["stage"] == "reply"
    assert runs[0]["run_kind"] in (None, "", "work")
    assert orch.calls == [(runs[0]["id"], "wake")]
    assert outcome == {
        "status": "created", "run_id": runs[0]["id"], "reused": False}
    assert not hasattr(mention_wake, "_admission_gate")
    assert not hasattr(mention_wake, "_admission_blocked")


def test_mention_wake_blocked_creation_records_reason(env, monkeypatch):
    conn = env
    _task(conn, "T-MBLOCK", assignee="dev")
    wf = _wf(conn, "T-MBLOCK")
    calls = _spy_admit_and_wake(monkeypatch)
    governance.set_freeze(conn, True)
    orch = _PumpOrch()
    outcome: dict = {}

    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MBLOCK"), "dev", "请处理",
        "human", _wf_row(conn, wf["id"]), outcome=outcome)

    assert woke is False
    assert len(calls) == 1
    assert calls[0].outcome_sink is outcome
    assert _task_runs(conn, "T-MBLOCK") == []
    assert orch.calls == []
    assert outcome["status"] == "blocked"
    assert outcome["blocked_by"] == "governance"
    assert "freeze" in outcome["reason"]
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-MBLOCK' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    assert "freeze" in json.loads(audit["payload_json"])["reason"]


def test_mention_wake_suspended_resume_goes_through_admit_and_wake(
        env, monkeypatch):
    conn = env
    _task(conn, "T-MRESUME", assignee="dev")
    assert mention_wake.wake_mentioned_role(
        conn, _PumpOrch(), "db", _task_row(conn, "T-MRESUME"), "dev",
        "先检查格式", "human", None)
    run = _task_runs(conn, "T-MRESUME")[0]
    assert runs_service.set_status(
        conn, run["id"], "suspended",
        suspend_kind=runs_service.SUSPEND_IDLE, from_statuses=("created",))
    conn.commit()
    calls = _spy_admit_and_wake(monkeypatch)
    orch = _PumpOrch()
    outcome: dict = {}

    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MRESUME"), "dev", "继续",
        "human", None, outcome=outcome)

    assert woke is True
    assert len(calls) == 1
    request = calls[0]
    assert request.surface == "mention.resume"
    assert request.existing_run["id"] == run["id"]
    assert request.gate_existing is True
    assert orch.calls == [(run["id"], "resume")]
    assert len(_task_runs(conn, "T-MRESUME")) == 1
    assert outcome.get("status") == "reused"
    assert outcome.get("run_id") == run["id"]


def test_mention_wake_waiting_human_defers_through_admit_and_wake(
        env, monkeypatch):
    conn = env
    _task(conn, "T-MWAIT", assignee="dev")
    run = runs_service.create_run(
        conn, "dev", "T-MWAIT", stage="reply", origin="mention")
    assert runs_service.set_status(
        conn, run["id"], "running", from_statuses=("created",))
    assert runs_service.set_status(
        conn, run["id"], "suspended",
        suspend_kind=runs_service.SUSPEND_WAITING_HUMAN,
        from_statuses=("running",))
    tasks_service.mention(
        conn, "T-MWAIT", "dev", "human", "请确认", need_reply=True,
        park=True, run_id=run["id"])
    conn.commit()
    calls = _spy_admit_and_wake(monkeypatch)
    orch = _PumpOrch()
    outcome: dict = {}

    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MWAIT"), "dev", "补充线索",
        "pm", None, outcome=outcome)

    assert woke is True
    assert orch.calls == []
    assert len(calls) == 1
    request = calls[0]
    assert request.deferred_reason == "target_waiting_human"
    assert request.existing_run["id"] == run["id"]
    assert outcome == {
        "status": "deferred", "reason": "target_waiting_human",
        "run_id": run["id"]}
    row = conn.execute(
        "SELECT wake_note FROM runs WHERE id=?", (run["id"],)).fetchone()
    assert "补充线索" in (row["wake_note"] or "")


def test_mention_wake_deferred_review_and_step_running_reasons(
        env, monkeypatch):
    conn = env
    _task(conn, "T-MREVIEW", assignee="dev")
    run = runs_service.create_run(
        conn, "dev", "T-MREVIEW", stage="reply", origin="mention")
    assert runs_service.set_status(
        conn, run["id"], "running", from_statuses=("created",))
    assert runs_service.set_status(
        conn, run["id"], "submitted", from_statuses=("running",))
    calls = _spy_admit_and_wake(monkeypatch)
    outcome: dict = {}

    assert mention_wake.wake_mentioned_role(
        conn, _PumpOrch(), "db", _task_row(conn, "T-MREVIEW"), "dev",
        "请处理", "human", None, outcome=outcome) is False
    assert calls[-1].deferred_reason == "target_in_review"
    assert outcome["status"] == "deferred"
    assert outcome["reason"] == "target_in_review"
    assert outcome["run_id"] == run["id"]
    assert outcome["target_status"] == "submitted"

    _task(conn, "T-MSTEP", assignee="dev")
    wf = _wf(conn, "T-MSTEP")
    step_run = runs_service.create_run(
        conn, "dev", "T-MSTEP", workflow_id=wf["id"], step_id="S1",
        origin="step")
    assert runs_service.set_status(
        conn, step_run["id"], "running", from_statuses=("created",))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id=? "
        "WHERE workflow_id=? AND step_id='S1'", (step_run["id"], wf["id"]))
    conn.commit()
    outcome2: dict = {}

    assert mention_wake.wake_mentioned_role(
        conn, _PumpOrch(), "db", _task_row(conn, "T-MSTEP"), "dev",
        "请处理", "human", _wf_row(conn, wf["id"]),
        outcome=outcome2) is False
    assert calls[-1].deferred_reason == "target_step_running"
    assert outcome2 == {
        "status": "deferred", "reason": "target_step_running",
        "run_id": step_run["id"]}


def test_mention_wake_pump_failure_records_backoff_outcome(
        env, monkeypatch):
    conn = env
    _task(conn, "T-MPFAIL", assignee="dev")
    wf = _wf(conn, "T-MPFAIL")
    _spy_admit_and_wake(monkeypatch)
    orch = _PumpOrch(fail=True)
    outcome: dict = {}

    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MPFAIL"), "dev", "请处理",
        "human", _wf_row(conn, wf["id"]), outcome=outcome)

    assert woke is False
    assert len(_task_runs(conn, "T-MPFAIL")) == 1
    assert outcome.get("status") == "pump_failed"
    assert outcome.get("backoff") is True


def test_mention_wake_preserves_reply_envelope(env, monkeypatch):
    conn = env
    _task(conn, "T-MENV", assignee="dev")
    wf = _wf(conn, "T-MENV")
    calls = _spy_admit_and_wake(monkeypatch)
    orch = _PumpOrch()
    source = {"task_id": "T-MENV", "workflow_id": wf["id"],
              "slice_id": "S1", "stage": "work"}
    target = {"task_id": "T-MENV", "stage": "reply"}

    woke = mention_wake.wake_mentioned_role(
        conn, orch, "db", _task_row(conn, "T-MENV"), "dev", "回复内容",
        "human", _wf_row(conn, wf["id"]),
        source_context_address=source, target_context_address=target,
        reply_scope="slice")

    assert woke is True
    assert len(calls) == 1
    runs = _task_runs(conn, "T-MENV")
    assert len(runs) == 1
    run = runs[0]
    assert run["run_kind"] == "reply"
    assert run["reply_scope"] == "slice"
    assert json.loads(run["source_context_address"]) == source
    assert json.loads(run["target_context_address"]) == target
    audits = conn.execute(
        "SELECT COUNT(*) AS n FROM audit WHERE task_id='T-MENV' "
        "AND action='context.reply_slot_resolved'").fetchone()["n"]
    assert audits == 1
    slots = conn.execute(
        "SELECT COUNT(*) AS n FROM context_slots WHERE task_id='T-MENV' "
        "AND role_slug='dev' AND scope='reply'").fetchone()["n"]
    assert slots == 1


def test_concurrent_mention_wake_creates_one_step_less_run(env):
    conn = env
    _task(conn, "T-MCONC", assignee="dev")
    wf = _wf(conn, "T-MCONC")
    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]
    task_row = _task_row(conn, "T-MCONC")
    wf_row = _wf_row(conn, wf["id"])
    barrier = threading.Barrier(2)
    outcomes: list = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        c = open_conn(db_path)
        try:
            barrier.wait(timeout=5)
            outcome: dict = {}
            woke = mention_wake.wake_mentioned_role(
                c, _PumpOrch(), db_path, task_row, "dev", f"消息{index}",
                "human", wf_row, outcome=outcome)
            with lock:
                outcomes.append((woke, outcome))
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors
    assert all(woke for woke, _ in outcomes)
    rows = _task_runs(conn, "T-MCONC")
    assert len(rows) == 1
    assert all(outcome.get("run_id") == rows[0]["id"]
               for _, outcome in outcomes)


def _scheduler_task_wake_env(conn, tid: str = "T-WAKE-TASK") -> dict:
    _task(conn, tid, assignee="dev")
    conn.execute("UPDATE tasks SET status='in_progress' WHERE id=?", (tid,))
    conn.commit()
    return _task_row(conn, tid)


def test_scheduler_task_wake_creates_run_through_admit_and_wake(
        env, monkeypatch):
    pytest.importorskip("anvil.graph")
    from anvil.scheduler import Scheduler

    conn = env
    _scheduler_task_wake_env(conn, "T-WAKE-TASK")
    calls = _spy_admit_and_wake(monkeypatch)
    orch = _PumpOrch()
    sched = Scheduler(
        conn.execute("PRAGMA database_list").fetchone()["file"], orch)
    req_id = wake_service.enqueue(
        conn, task_id="T-WAKE-TASK", role_slug="dev",
        reason="delegation.rejected", note="[委派打回] 请返工")
    conn.commit()

    sched._flush_wake_requests(conn)

    assert len(calls) == 1
    request = calls[0]
    assert request.surface == "wake.request"
    assert request.task_id == "T-WAKE-TASK"
    assert request.wake_note == "[委派打回] 请返工"
    assert request.wake_note_on_create is True
    runs = _task_runs(conn, "T-WAKE-TASK")
    assert len(runs) == 1
    assert "[委派打回]" in (runs[0]["wake_note"] or "")
    assert orch.calls == [(runs[0]["id"], "wake")]
    row = conn.execute(
        "SELECT status FROM wake_requests WHERE id=?", (req_id,)).fetchone()
    assert row["status"] == "done"


def test_scheduler_task_wake_blocked_keeps_request_pending(env, monkeypatch):
    pytest.importorskip("anvil.graph")
    from anvil.scheduler import Scheduler

    conn = env
    _scheduler_task_wake_env(conn, "T-WAKE-BLK")
    calls = _spy_admit_and_wake(monkeypatch)
    governance.set_freeze(conn, True)
    orch = _PumpOrch()
    sched = Scheduler(
        conn.execute("PRAGMA database_list").fetchone()["file"], orch)
    req_id = wake_service.enqueue(
        conn, task_id="T-WAKE-BLK", role_slug="dev",
        reason="delegation.rejected", note="[委派打回] 请返工")
    conn.commit()

    sched._flush_wake_requests(conn)

    assert len(calls) == 1
    assert _task_runs(conn, "T-WAKE-BLK") == []
    assert orch.calls == []
    row = conn.execute(
        "SELECT status, detail FROM wake_requests WHERE id=?",
        (req_id,)).fetchone()
    assert row["status"] == "pending"
    assert "freeze" in (row["detail"] or "")
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE task_id='T-WAKE-BLK' "
        "AND action='dispatch.suppressed' ORDER BY id DESC LIMIT 1").fetchone()
    assert audit is not None
    assert "freeze" in json.loads(audit["payload_json"])["reason"]


def test_scheduler_task_wake_reuses_run_and_requeues_on_pump_failure(
        env, monkeypatch):
    pytest.importorskip("anvil.graph")
    from anvil.scheduler import Scheduler

    conn = env
    _scheduler_task_wake_env(conn, "T-WAKE-RUN")
    run = runs_service.create_run(
        conn, "dev", "T-WAKE-RUN", stage="reply", origin="mention")
    assert runs_service.set_status(
        conn, run["id"], "suspended",
        suspend_kind=runs_service.SUSPEND_IDLE, from_statuses=("created",))
    conn.commit()
    calls = _spy_admit_and_wake(monkeypatch)
    orch = _PumpOrch(fail=True)
    sched = Scheduler(
        conn.execute("PRAGMA database_list").fetchone()["file"], orch)
    req_id = wake_service.enqueue(
        conn, task_id="T-WAKE-RUN", role_slug="dev",
        reason="delegation.rejected", note="[委派打回] 请返工")
    conn.commit()

    sched._flush_wake_requests(conn)

    assert len(calls) == 1
    request = calls[0]
    assert request.existing_run["id"] == run["id"]
    assert "请返工" in (request.wake_note or "")
    assert len(_task_runs(conn, "T-WAKE-RUN")) == 1
    row = conn.execute(
        "SELECT status, attempts FROM wake_requests WHERE id=?",
        (req_id,)).fetchone()
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    run_row = conn.execute(
        "SELECT wake_note FROM runs WHERE id=?", (run["id"],)).fetchone()
    assert "请返工" in (run_row["wake_note"] or "")


def test_governance_wake_goes_through_admit_and_wake_and_audits(
        env, monkeypatch):
    conn = env
    _task(conn, "T-GW", assignee="dev")
    calls = _spy_admit_and_wake(monkeypatch)

    assert governance._wake(conn, "dev", "T-GW") is True
    assert len(calls) == 1
    request = calls[0]
    assert request.surface == "governance._wake"
    assert request.task_id == "T-GW"
    assert request.on_created is not None
    conn.commit()
    assert len(_task_runs(conn, "T-GW")) == 1
    audit = conn.execute(
        "SELECT 1 FROM audit WHERE task_id='T-GW' AND action='wake'").fetchone()
    assert audit is not None

    assert governance._wake(conn, "dev", "T-GW") is False
    assert len(_task_runs(conn, "T-GW")) == 1
    conn.commit()
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM audit WHERE task_id='T-GW' "
        "AND action='wake'").fetchone()["n"] == 1


# ---------------------------------------------------------------------------
# #431 transaction boundary, audit flag, canonical request fields
# ---------------------------------------------------------------------------


def test_admit_and_wake_preserves_caller_owned_transaction(env):
    """Caller-owned transactions stay atomic even with hooks and pump."""
    conn = env
    _task(conn, "T-TX-ROLLBACK")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
        ("caller_tx_marker", "1", now_iso()))
    assert conn.in_transaction
    pumped: list = []

    outcome = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-TX-ROLLBACK", role_slug="dev", stage="reply",
            surface="test.tx", prompt="tx",
            on_admitted=lambda run, admitted: None,
            pump=lambda run, event: pumped.append((run["id"], event)),
        ),
    )

    assert outcome.status == "created"
    assert pumped == [(outcome.run_id, "wake")]
    assert conn.in_transaction
    conn.rollback()
    assert _task_runs(conn, "T-TX-ROLLBACK") == []

    _task(conn, "T-TX-COMMIT")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
        ("caller_tx_commit", "1", now_iso()))
    assert conn.in_transaction
    committed = step_less_admission.admit_and_wake(
        conn,
        step_less_admission.AdmissionRequest(
            task_id="T-TX-COMMIT", role_slug="dev", stage="reply",
            surface="test.tx", prompt="tx",
            on_admitted=lambda run, admitted: None,
            pump=lambda run, event: None,
        ),
    )
    assert committed.status == "created"
    assert conn.in_transaction
    conn.commit()
    assert [row["id"] for row in _task_runs(conn, "T-TX-COMMIT")] == [
        committed.run_id]


def test_admit_and_wake_respects_audit_false_for_early_blocks(env):
    conn = env

    def _suppressed_count():
        return conn.execute(
            "SELECT COUNT(*) AS n FROM audit "
            "WHERE action='dispatch.suppressed'").fetchone()["n"]

    before = _suppressed_count()
    _task(conn, "T-NA")
    missing_role = governance.admit_step_less_run(
        conn, task=_task_row(conn, "T-NA"), role="", audit=False)
    missing_task = step_less_admission.admit_and_wake(
        conn, task_id="T-MISSING", role_slug="dev", surface="test.audit",
        audit=False)

    assert missing_role.allowed is False
    assert missing_task.allowed is False
    assert _suppressed_count() == before

    audited_role = governance.admit_step_less_run(
        conn, task=None, role="", audit=True)
    assert audited_role.allowed is False
    assert _suppressed_count() == before + 1
    audited_task = step_less_admission.admit_and_wake(
        conn, task_id="T-MISSING", role_slug="dev", surface="test.audit",
        audit=True)
    assert audited_task.allowed is False
    assert _suppressed_count() == before + 2


def test_admission_module_exposes_canonical_fields_only():
    import dataclasses

    assert not hasattr(step_less_admission, "ReplySlotBinding")
    assert not hasattr(step_less_admission, "AdmitRequest")
    assert not hasattr(step_less_admission, "deferred_outcome")
    names = {
        item.name
        for item in dataclasses.fields(step_less_admission.AdmissionRequest)
    }
    assert "role_slug" in names and "cycle_key" in names
    for legacy in ("role", "slice_key", "routing", "source", "metadata",
                   "source_context_address", "target_context_address",
                   "reply_scope"):
        assert legacy not in names, legacy


# ---------------------------------------------------------------------------
# #432 mention reply envelope: backfilled task-scope mention vs explicit reply
# ---------------------------------------------------------------------------


def test_backfilled_task_scope_mention_wake_stays_ordinary_work_run(env):
    from anvil.services import mentions

    conn = env
    _task(conn, "T-MBACK", assignee="dev")
    tasks_service.mention(
        conn, "T-MBACK", "human", "dev", "请确认", need_reply=True, park=True)
    conn.commit()
    row = conn.execute(
        "SELECT id FROM mention_deliveries WHERE task_id='T-MBACK' "
        "AND role_slug='dev'").fetchone()
    assert row is not None
    # Simulate the v1.86.1 migration backfill of legacy task-scope rows.
    conn.execute(
        "UPDATE mention_deliveries SET state='pending', reply_required=1, "
        "source_context_address=?, target_context_address=?, "
        "reply_scope='task', attempts=0, next_attempt_at=NULL WHERE id=?",
        (json.dumps({"task_id": "T-MBACK"}),
         json.dumps({"task_id": "T-MBACK"}), row["id"]))
    conn.commit()

    orch = _PumpOrch()
    report = mentions.process_due(
        conn, orchestrator=orch, db_path="db", now=now_iso())

    assert report["woken"] == 1
    runs = _task_runs(conn, "T-MBACK")
    assert len(runs) == 1
    run = runs[0]
    assert run["run_kind"] in (None, "", "work")
    assert run["reply_scope"] == "mention"
    slots = conn.execute(
        "SELECT COUNT(*) AS n FROM context_slots WHERE task_id='T-MBACK' "
        "AND role_slug='dev' AND scope='reply'").fetchone()["n"]
    assert slots == 0
    assert orch.calls == [(run["id"], "wake")]
