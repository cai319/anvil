"""#431: deep step-less admission/wake module and replies/reminders migration.

The module owns transactional admission, one non-terminal run per
``(task, role, stage)`` (queued/suspended included), reply slot binding/audit
and blocked-reason persistence.  Tests exercise the public service seams.
"""
from __future__ import annotations

import threading

import pytest

from anvil import config
from anvil.db import connect, open_conn
from anvil.services import governance
from anvil.services import reminders
from anvil.services import replies
from anvil.services import roles as roles_service
from anvil.services import runs as runs_service
from anvil.services import step_less_admission
from anvil.services import tasks as tasks_service
from anvil.util import now_iso


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "DISPATCH_CIRCUIT_BREAKER", False)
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

