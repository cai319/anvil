"""Ticket #327 (L7): ``anvil lesson consolidate`` CLI seam.

The CLI stays a thin HTTP client: ``--apply`` posts to the explicit backlog
consolidation endpoint; without it the command previews through the read-only
dry-run report.
"""
from __future__ import annotations

from typer.testing import CliRunner

import anvil_cli.main as cli

runner = CliRunner()


def _invoke(monkeypatch, args):
    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "body": body,
                      "params": params})
        return {"dry_run": method == "GET", "mode": "enforce"}

    monkeypatch.setattr(cli, "_call", fake_call)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    return calls


def test_lesson_consolidate_without_apply_previews(monkeypatch):
    calls = _invoke(monkeypatch, [
        "lesson", "consolidate", "--repo", "repo-a", "--limit", "10", "--json"])

    assert calls == [{
        "method": "GET",
        "path": "/api/v1/lessons/consolidation/dry-run",
        "body": None,
        "params": {"repo": "repo-a", "limit": 10},
    }]


def test_lesson_consolidate_apply_posts_to_the_backlog_endpoint(monkeypatch):
    calls = _invoke(monkeypatch, [
        "lesson", "consolidate", "--apply", "--repo", "repo-a",
        "--limit", "10", "--json"])

    assert calls == [{
        "method": "POST",
        "path": "/api/v1/lessons/consolidation/apply",
        "body": None,
        "params": {"repo": "repo-a", "limit": 10},
    }]


def test_lesson_review_posts_the_human_verdict(monkeypatch):
    calls = _invoke(monkeypatch, [
        "lesson", "review", "--cluster", "repo-a:L1,L2",
        "--verdict", "keep-separate", "--json"])

    assert calls == [{
        "method": "POST",
        "path": "/api/v1/lessons/consolidation/review",
        "body": {"cluster_id": "repo-a:L1,L2", "verdict": "keep_separate"},
        "params": None,
    }]
