"""Operational logging stays separate from the audit ledger."""
import json
import queue
from collections import deque

import pytest

from anvil import config, diagnostics, request_context
from tests.conftest import API, human_headers


@pytest.fixture(autouse=True)
def isolated_events(monkeypatch):
    monkeypatch.setattr(diagnostics, "_recent", deque(maxlen=4))
    monkeypatch.setattr(config, "LOG_LEVEL", "WARNING")


def test_bounded_severity_and_context(monkeypatch):
    with request_context.request_scope("trace-23"):
        diagnostics.record("DEBUG", "task", "transition")
        diagnostics.record("ERROR", "runtime", "run_state", task_id="t1",
                         reason="private text\nnot a code")
    rows = diagnostics.snapshot("DEBUG", None, "", 5)["items"]
    assert len(rows) == 1
    assert rows[0]["context"] == {"task_id": "t1", "request_id": "trace-23"}
    monkeypatch.setattr(config, "LOG_LEVEL", "DEBUG")
    for i in range(9):
        diagnostics.record("DEBUG", "scheduler", "tick", duration_ms=i)
    assert [r["context"]["duration_ms"] for r in
            diagnostics.snapshot("DEBUG", None, "", 5)["items"]] == ["8.0", "7.0", "6.0", "5.0"]


async def test_frontend_report_and_filtered_query(client):
    headers = human_headers()
    res = await client.post(f"{API}/system/frontend-metrics", headers=headers, json={
        "diagnostics": [{"event": "request_ok"}, {"event": "network_error"},
                        {"event": "http_error", "request_id": "trace-x", "status": 503}],
    })
    assert res.status_code == 200
    res = await client.get(f"{API}/system/diagnostics?minimum=ERROR&source=frontend&q=TRACE-X",
                           headers=headers)
    assert res.status_code == 200
    assert res.json()["level"] == "WARNING"
    assert [r["event"] for r in res.json()["items"]] == ["http_error"]
    all_rows = await client.get(f"{API}/system/diagnostics?minimum=DEBUG&source=frontend", headers=headers)
    assert len(all_rows.json()["items"]) == 2
    assert (await client.get(f"{API}/system/diagnostics?limit=501", headers=headers)).status_code == 422
    for events in [[{"event": "free text"}], [{"event": "script_error"}] * 51]:
        res = await client.post(f"{API}/system/frontend-metrics", headers=headers,
                                json={"diagnostics": events})
        assert res.status_code == 422


def test_archive_rolls_and_drains_on_shutdown(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_MAX_BYTES", 1024)
    monkeypatch.setattr(config, "LOG_BACKUPS", 2)
    diagnostics.configure_archive(tmp_path)
    try:
        for i in range(80):
            diagnostics.record("ERROR", "runtime", "run_state", run_id=f"run-{i}",
                               role="开发", reason="private content is not a code")
    finally:
        diagnostics.close_archive()
    assert len(list(tmp_path.glob("diagnostics.jsonl*"))) == 3
    rows = (tmp_path / "diagnostics.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(rows[-1])["context"] == {"role": "开发", "run_id": "run-79"}

def test_archive_retains_space_for_faults_during_debug_burst(monkeypatch):
    monkeypatch.setattr(config, "LOG_LEVEL", "DEBUG")
    monkeypatch.setattr(diagnostics, "_listener", object())
    monkeypatch.setattr(diagnostics, "_queue", queue.Queue(maxsize=3))
    monkeypatch.setattr(diagnostics, "_dropped", 0)
    monkeypatch.setattr(diagnostics, "_BACKLOG_LIMITS", {"DEBUG": 1, "WARNING": 2})
    for severity in ["DEBUG", "DEBUG", "WARNING", "WARNING", "ERROR", "ERROR"]:
        diagnostics.record(severity, "scheduler", "tick")
    assert diagnostics.snapshot("DEBUG", None, "", 4)["dropped"] == 3
    assert [diagnostics._queue.get_nowait().levelname for _ in range(3)] == [
        "DEBUG", "WARNING", "ERROR"]
