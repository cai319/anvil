"""#449: CLI ``task list`` keeps the legacy full-list GET /api/v1/tasks route.

The paginated compact endpoint (``GET /api/v1/tasks/page``) serves the lobby;
CLI and older callers stay on the legacy list contract without an envelope.
"""
from __future__ import annotations

import pytest
from typer.testing import CliRunner

import anvil_cli.main as cli

runner = CliRunner()


@pytest.fixture
def captured(monkeypatch):
    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "body": body,
                      "params": params})
        return [{
            "id": "T-LEGACY",
            "title": "legacy task",
            "status": "done",
            "description": "full legacy field kept",
        }]

    monkeypatch.setattr(cli, "_call", fake_call)
    return calls


def test_task_list_default_still_requests_legacy_tasks_endpoint(captured):
    r = runner.invoke(cli.app, ["task", "list"])
    assert r.exit_code == 0, r.output
    call = captured[-1]
    assert call["method"] == "GET"
    assert call["path"] == "/api/v1/tasks"
    assert call["params"] == {}
    assert "T-LEGACY" in r.output


def test_task_list_filters_stay_on_legacy_endpoint(captured):
    r = runner.invoke(cli.app, [
        "task", "list", "--type", "bug", "--tag", "urgent",
        "--parent", "T-ROOT"])
    assert r.exit_code == 0, r.output
    call = captured[-1]
    assert call["method"] == "GET"
    assert call["path"] == "/api/v1/tasks"
    assert call["params"] == {
        "type": "bug", "tag": "urgent", "parent_id": "T-ROOT",
    }
