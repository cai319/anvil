"""#491: request_id propagation API -> scheduler -> run logs."""
from __future__ import annotations

import logging

import pytest

from anvil import config, diagnostics, request_context
from anvil.db import connect as db_connect, open_conn
from anvil.scheduler import Scheduler
from anvil.services import runs as runs_service
from anvil.services import wake as wake_service
from anvil.services import workflow as wf_service
from tests.conftest import API, auth_headers, human_headers, role_payload, runtime_payload
from tests.graph.conftest import make_env

pytestmark = pytest.mark.usefixtures("client")


def test_request_context_scope_isolated_and_sanitized():
    assert request_context.get_request_id() is None
    with request_context.request_scope("req-scope-1"):
        assert request_context.get_request_id() == "req-scope-1"
        with request_context.request_scope(None):
            assert request_context.get_request_id() == "req-scope-1"
        with request_context.request_scope("req-scope-2"):
            assert request_context.get_request_id() == "req-scope-2"
        assert request_context.get_request_id() == "req-scope-1"
    assert request_context.get_request_id() is None
    assert request_context.sanitize_request_id("req-ok_1.2:3") == "req-ok_1.2:3"
    assert request_context.sanitize_request_id("bad id\n") is None
    assert request_context.sanitize_request_id("x" * 200) is None
    assert request_context.sanitize_request_id("") is None


async def test_http_request_id_is_honored_echoed_and_logged(client, caplog):
    caplog.set_level(logging.DEBUG, logger="anvil.access")
    r = await client.get(
        f"{API}/tasks", headers={**human_headers(), "X-Request-Id": "req-api-1"})
    assert r.status_code == 200, r.text
    assert r.headers.get("X-Request-Id") == "req-api-1"
    assert "id=req-api-1" in caplog.text
    assert f"path={API}/tasks" in caplog.text

    generated = await client.get(f"{API}/tasks", headers=human_headers())
    assert generated.status_code == 200
    header = generated.headers.get("X-Request-Id")
    assert header and len(header) >= 8
    assert header != "req-api-1"

    unsafe = await client.get(
        f"{API}/tasks",
        headers={**human_headers(), "X-Request-Id": "bad id with spaces"})
    assert unsafe.status_code == 200
    assert unsafe.headers.get("X-Request-Id") != "bad id with spaces"
    assert unsafe.headers.get("X-Request-Id")


async def test_http_created_run_persists_request_id_in_log_and_run(
        client, app, monkeypatch):
    from anvil.services import daemon as daemon_service

    monkeypatch.setattr(daemon_service, "get_manager", lambda: None)
    app.state.orchestrator = None
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload(), headers=auth_headers())

    r = await client.post(
        f"{API}/runs", json={"role_slug": "qa-role"}, headers={
            **human_headers(), "X-Request-Id": "req-run-1"})
    assert r.status_code == 201, r.text
    assert r.headers.get("X-Request-Id") == "req-run-1"
    rid = r.json()["id"]

    detail = await client.get(f"{API}/runs/{rid}", headers=human_headers())
    assert detail.status_code == 200
    assert detail.json()["request_id"] == "req-run-1"
    log_conn = open_conn(app.state.db_path)
    try:
        log_row = runs_service.get_run(log_conn, rid)
    finally:
        log_conn.close()
    assert log_row["request_id"] == "req-run-1"
    log_text = open(log_row["log_path"], encoding="utf-8").read()
    assert "request_id=req-run-1" in log_text


def test_scheduler_advance_propagates_workflow_request_id_into_run_and_log(
        tmp_path, monkeypatch, caplog):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,scope_paths_json,"
            "acceptance_json,created_at,updated_at) VALUES "
            "('T-REQ','t','todo','[]','[]','2026-01-01T00:00:00',"
            "'2026-01-01T00:00:00')")
        conn.commit()
        with request_context.request_scope("req-flow-1"):
            wf = wf_service.create_workflow(conn, "T-REQ", {"steps": [
                {"id": "S1", "title": "slice", "role": "dev"}]})
        assert wf["request_id"] == "req-flow-1"
    finally:
        conn.close()

    caplog.set_level(logging.DEBUG, logger="anvil.scheduler")
    Scheduler(env["db_path"], env["orch"]).tick_once()

    conn = open_conn(env["db_path"])
    try:
        run = conn.execute(
            "SELECT * FROM runs WHERE workflow_id=? ORDER BY started_at DESC LIMIT 1",
            (wf["id"],)).fetchone()
    finally:
        conn.close()
    assert run is not None, "scheduler should create the step Run"
    assert run["request_id"] == "req-flow-1"
    log_text = open(run["log_path"], encoding="utf-8").read()
    assert "request_id=req-flow-1" in log_text
    assert "request_id=req-flow-1" in caplog.text


def test_wake_request_carries_request_id_to_scheduler_and_run(
        tmp_path, monkeypatch, caplog):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "LOG_LEVEL", "DEBUG")
    conn = open_conn(env["db_path"])
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,scope_paths_json,"
            "acceptance_json,created_at,updated_at) VALUES "
            "('T-WAKE','t','todo','[]','[]','2026-01-01T00:00:00',"
            "'2026-01-01T00:00:00')")
        conn.commit()
        wf = wf_service.create_workflow(conn, "T-WAKE", {"steps": [
            {"id": "S1", "title": "slice", "role": "dev"}]})
        with request_context.request_scope("req-wake-1"):
            wake_id = wake_service.enqueue(
                conn, task_id="T-WAKE", role_slug="dev", reason="mention",
                note="please continue", workflow_id=wf["id"], step_id="S1")
        conn.commit()
        row = conn.execute(
            "SELECT request_id FROM wake_requests WHERE id=?", (wake_id,)).fetchone()
        assert row["request_id"] == "req-wake-1"

        caplog.set_level(logging.DEBUG, logger="anvil.scheduler")
        sched = Scheduler(env["db_path"], env["orch"])
        # Flush the wake request phase directly so the wake scope (not the
        # earlier advance phase) creates the pending step Run.
        sched._flush_wake_requests(conn)
        conn.commit()
    finally:
        conn.close()

    conn = open_conn(env["db_path"])
    try:
        run = conn.execute(
            "SELECT * FROM runs WHERE workflow_id=? ORDER BY started_at DESC LIMIT 1",
            (wf["id"],)).fetchone()
    finally:
        conn.close()
    assert run is not None
    assert run["request_id"] == "req-wake-1"
    assert "request_id=req-wake-1" in open(
        run["log_path"], encoding="utf-8").read()
    assert "request_id=req-wake-1" in caplog.text
    events = diagnostics.snapshot("DEBUG", None, "req-wake-1", 20)["items"]
    assert {"wake_queued", "wake_result", "run_created"} <= {e["event"] for e in events}
    assert any(e["context"].get("run_id") == run["id"] for e in events)


def test_run_created_with_explicit_request_id_and_existing_log(
        tmp_path, monkeypatch):
    conn = db_connect(str(tmp_path / "trace.db"))
    try:
        now = "2026-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','t','todo',?,?)", (now, now))
        conn.commit()
        run = runs_service.create_run(conn, "dev", "T1",
                                      request_id="req-explicit")
        assert run["request_id"] == "req-explicit"
        text = open(run["log_path"], encoding="utf-8").read()
        assert "request_id=req-explicit" in text
    finally:
        conn.close()
