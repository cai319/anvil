"""Ticket #326 (L6): ``anvil lesson dry-run`` CLI seam.

The CLI is a thin HTTP client (design §7.2): the dry-run command must hit the
read-only consolidation report endpoint and pass the repo/limit filters.
"""
from __future__ import annotations

from typer.testing import CliRunner

import anvil_cli.main as cli

runner = CliRunner()


def test_lesson_dry_run_reads_the_consolidation_report(monkeypatch):
    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "body": body,
                      "params": params})
        return {"dry_run": True, "writes": 0, "repos": []}

    monkeypatch.setattr(cli, "_call", fake_call)

    result = runner.invoke(
        cli.app, ["lesson", "dry-run", "--repo", "repo-a", "--limit", "10",
                  "--json"])

    assert result.exit_code == 0, result.output
    assert calls == [{
        "method": "GET",
        "path": "/api/v1/lessons/consolidation/dry-run",
        "body": None,
        "params": {"repo": "repo-a", "limit": 10},
    }]
