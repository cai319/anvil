"""#301: process_exit classification and recovery stop for provider limits."""
from __future__ import annotations

from pathlib import Path

import pytest

from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import runs as runs_service

from tests.graph.conftest import make_env, seed_task_run


def _running_run(env, log_text: str = "") -> tuple[str, Path]:
    conn = open_conn(env["db_path"])
    try:
        run = runs_service.create_run(conn, "dev", task_id=None)
        runs_service.set_status(conn, run["id"], "running")
        path = Path(run["log_path"])
        if log_text:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(log_text + "\n")
    finally:
        conn.close()
    return run["id"], path


def _get(env, rid):
    conn = open_conn(env["db_path"])
    try:
        return runs_service.get_run(conn, rid)
    finally:
        conn.close()


def test_process_exit_quota_evidence_is_canonical(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rid, path = _running_run(
        env, "[assistant] 429 Too Many Requests: daily token quota exhausted (TPD)")
    env["orch"].pump(env["db_path"], rid, "process_exit", {"exit_code": 1,
        "failure_evidence": {"error": {"code": "insufficient_quota"}}})
    run = _get(env, rid)
    assert run["status"] == "failed"
    assert run["failure_class"] == "quota_exhausted"
    ref = run["failure_log_tail_ref"]
    assert ref["kind"] == "run_log"
    assert ref["run_id"] == rid
    assert ref["log_path"] == str(path)
    assert ref["total_bytes"] == path.stat().st_size
    assert ref["url"] == f"/runs/{rid}/log"


def test_process_exit_quoted_429_is_not_a_provider_error(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rid, _path = _running_run(env, "[assistant] HTTP 429 Too Many Requests")
    env["orch"].pump(env["db_path"], rid, "process_exit", {"exit_code": 1})
    assert _get(env, rid)["failure_class"] == "agent_exit_1"


def test_process_exit_ordinary_failure_keeps_agent_exit_1(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rid, _path = _running_run(env, "[assistant] boom: TypeError")
    env["orch"].pump(env["db_path"], rid, "process_exit", {"exit_code": 1})
    assert _get(env, rid)["failure_class"] == "agent_exit_1"


def test_process_exit_refines_generic_agent_exit_process(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rid, _path = _running_run(env, "[assistant] 429 rate_limit exceeded")
    env["orch"].pump(env["db_path"], rid, "process_exit",
                     {"exit_code": 1, "failure_class": "agent_exit_process",
                      "failure_evidence": {"status": 429}})
    assert _get(env, rid)["failure_class"] == "rate_limited"


def _start_task_run_with_log(env, log_text: str):
    run = seed_task_run(env)
    conn = open_conn(env["db_path"])
    try:
        runs_service.set_status(conn, run["id"], "running")
        path = Path(run["log_path"])
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(log_text + "\n")
    finally:
        conn.close()
    return run["id"], path


@pytest.mark.parametrize("exit_code", [0, None])
def test_process_exit_zero_or_none_quota_is_failed_and_opens_circuit(
        tmp_path, monkeypatch, exit_code):
    """P3: a provider quota failure with exit 0/None is failed, not abandoned."""
    env = make_env(tmp_path, monkeypatch)
    rid, path = _start_task_run_with_log(
        env, "[assistant] 429 Too Many Requests: daily token quota exhausted (TPD)")

    env["orch"].pump(env["db_path"], rid, "process_exit", {"exit_code": exit_code,
        "failure_evidence": {"status": 429, "error": {"type": "insufficient_quota"}}})

    run = _get(env, rid)
    assert run["status"] == "failed"
    assert run["failure_class"] == "quota_exhausted"
    assert run["failure_log_tail_ref"]["run_id"] == rid
    assert run["failure_log_tail_ref"]["log_path"] == str(path)

    from anvil.services import runtime_quota
    conn = open_conn(env["db_path"])
    try:
        incident = runtime_quota.get_incident(conn, "claude-code")
    finally:
        conn.close()
    assert incident is not None and incident["state"] == "open"
    assert incident["failure_class"] == "quota_exhausted"
    assert incident["escalation_todo_id"]  # exactly one escalation card


def test_process_exit_zero_exit_ordinary_log_stays_abandoned(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rid, _path = _start_task_run_with_log(env, "[assistant] done, no submit")
    env["orch"].pump(env["db_path"], rid, "process_exit", {"exit_code": 0})
    assert _get(env, rid)["status"] == "abandoned"


def test_process_exit_turn_completion_with_quota_text_stays_completed(
        tmp_path, monkeypatch):
    """A successful turn completion is never reclassified from log text alone."""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    try:
        run = runs_service.create_run(
            conn, "dev", task_id=None, completion_policy="turn")
        runs_service.set_status(conn, run["id"], "running")
        with open(Path(run["log_path"]), "a", encoding="utf-8") as fh:
            fh.write("[assistant] 429 Too Many Requests (historical)\n")
    finally:
        conn.close()
    env["orch"].pump(env["db_path"], run["id"], "process_exit", {"exit_code": 0})
    assert _get(env, run["id"])["status"] == "completed"


def _seed_failed_task_run(env, *, failure_class: str, run_id: str = "R-LIMIT"):
    from anvil.util import now_iso

    now = now_iso()
    conn = open_conn(env["db_path"])
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,scope_paths_json,acceptance_json,"
            "created_at,updated_at) VALUES ('T-LIMIT','t','in_progress','[]','[]',?,?)",
            (now, now))
        conn.execute(
            "INSERT INTO runs (id,role_slug,task_id,status,started_at,ended_at,"
            "failure_class) VALUES (?, 'dev', 'T-LIMIT', 'failed', ?, ?, ?)",
            (run_id, now, now, failure_class))
        conn.commit()
        Scheduler(env["db_path"], env["orch"])._recover_failed_runs(conn)
        rows = conn.execute("SELECT * FROM runs WHERE task_id='T-LIMIT'").fetchall()
        events = conn.execute(
            "SELECT payload_json FROM events WHERE event_type='run.recovery_exhausted'"
        ).fetchall()
        return rows, events
    finally:
        conn.close()


def test_recovery_does_not_retry_quota_exhausted(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rows, events = _seed_failed_task_run(env, failure_class="quota_exhausted")
    assert len(rows) == 1  # no fresh run was created
    assert rows[0]["recovery_exhausted"] == 1
    assert rows[0]["failure_class"] == "quota_exhausted"
    assert any('"failure_class": "quota_exhausted"' in e["payload_json"]
               for e in events)


def test_recovery_does_not_retry_rate_limited(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rows, events = _seed_failed_task_run(env, failure_class="rate_limited",
                                         run_id="R-RATE")
    assert len(rows) == 1
    assert rows[0]["recovery_exhausted"] == 1
    assert any('"failure_class": "rate_limited"' in e["payload_json"]
               for e in events)


@pytest.mark.parametrize("exit_code,expected", [(0, "abandoned"), (1, "failed")])
def test_transcript_cannot_open_provider_circuit(tmp_path, monkeypatch, exit_code, expected):
    from anvil.services import runtime_quota

    env = make_env(tmp_path, monkeypatch)
    rid, _ = _start_task_run_with_log(
        env, '[assistant] API Error: 429 Too Many Requests\n'
             '{"error":{"status":429,"type":"insufficient_quota"}}\n'
             '[error] quota exhausted (TPD)')
    env["orch"].pump(env["db_path"], rid, "process_exit", {"exit_code": exit_code})
    run = _get(env, rid)
    assert run["status"] == expected
    assert run["failure_class"] in (None, "agent_exit_1")
    conn = open_conn(env["db_path"])
    try:
        assert runtime_quota.get_incident(conn, "claude-code") is None
    finally:
        conn.close()


@pytest.mark.parametrize("event,expected", [
    ({"type": "result", "is_error": True, "error": {"status": 429}}, "rate_limited"),
    ({"type": "assistant", "error": "rate_limit", "message": {"content": []}},
     "rate_limited"),
    ({"type": "error", "error": {"type": "insufficient_quota"}}, "quota_exhausted"),
])
def test_daemon_structured_provider_error_reaches_circuit(tmp_path, monkeypatch, event, expected):
    import json
    from functools import partial
    from unittest.mock import Mock
    from anvil.main import _pump_role_exit
    from anvil.services import runtime_quota
    from anvil.services.daemon import DaemonManager

    env = make_env(tmp_path, monkeypatch)
    rid, _ = _start_task_run_with_log(env, "[assistant] normal message")
    run = _get(env, rid)
    mgr = DaemonManager(env["db_path"], enabled=False)
    mgr.on_exit = partial(_pump_role_exit, env["db_path"], env["orch"])
    role = mgr._role(run["role_slug"])
    role.current_run_id = rid
    role.current_task_id = run["task_id"]
    proc = role.proc = Mock(pid=1234567)
    proc.poll.return_value = 0
    proc.stdout = [json.dumps(event).encode()]
    mgr._reader_loop(role)
    assert _get(env, rid)["failure_class"] == expected
    conn = open_conn(env["db_path"])
    try:
        incident = runtime_quota.get_incident(conn, "claude-code")
        assert incident and incident["failure_class"] == expected
    finally:
        conn.close()
