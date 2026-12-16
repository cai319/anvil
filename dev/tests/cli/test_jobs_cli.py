"""#453: background job CLI maps to the jobs API and waits/retries."""
from __future__ import annotations

from typer.testing import CliRunner

import anvil_cli.main as cli

runner = CliRunner()


def _invoke(monkeypatch, args, responses):
    calls: list[dict] = []
    queue = list(responses)

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "body": body,
                      "params": params})
        return queue.pop(0) if queue else {}

    monkeypatch.setattr(cli, "_call", fake_call)
    result = runner.invoke(cli.app, args)
    return result, calls


def test_job_list_forwards_filters(monkeypatch):
    result, calls = _invoke(
        monkeypatch, ["job", "list", "--kind", "role.generate", "--status",
                      "failed", "--task", "T-1", "--limit", "5", "--json"],
        [[{"id": "j1", "status": "failed"}]])

    assert result.exit_code == 0, result.output
    assert calls == [{
        "method": "GET",
        "path": "/api/v1/jobs",
        "body": None,
        "params": {"limit": "5", "kind": "role.generate", "status": "failed",
                   "task_id": "T-1"},
    }]


def test_job_status_and_retry_endpoints(monkeypatch):
    result, calls = _invoke(
        monkeypatch, ["job", "status", "j1", "--json"],
        [{"id": "j1", "status": "failed", "error": "boom"}])
    assert result.exit_code == 0, result.output
    assert calls[-1]["path"] == "/api/v1/jobs/j1"

    result, calls = _invoke(
        monkeypatch, ["job", "retry", "j1", "--json"],
        [{"id": "j1", "status": "queued"}])
    assert result.exit_code == 0, result.output
    assert calls[-1] == {
        "method": "POST", "path": "/api/v1/jobs/j1/retry", "body": {},
        "params": None,
    }


def test_job_wait_succeeds_and_fails_with_exit_code(monkeypatch):
    result, calls = _invoke(
        monkeypatch, ["job", "wait", "j1", "--json"],
        [{"id": "j1", "status": "running"},
         {"id": "j1", "status": "succeeded", "result": {"ok": True}}])
    assert result.exit_code == 0, result.output
    assert calls[-1]["path"] == "/api/v1/jobs/j1"
    assert '"succeeded"' in result.output

    result, _ = _invoke(
        monkeypatch, ["job", "wait", "j2", "--json"],
        [{"id": "j2", "status": "failed", "error": "boom"}])
    assert result.exit_code == 1
    assert "boom" in result.output


def test_sandbox_self_check_async_flag_forwards_query(monkeypatch):
    result, calls = _invoke(
        monkeypatch, ["sandbox", "self-check", "--async", "--json"],
        [{"id": "j3", "status": "queued"}])
    assert result.exit_code == 0, result.output
    assert calls[-1]["path"] == "/api/v1/sandbox/self-check"
    assert calls[-1]["params"] == {"async": "true"}
