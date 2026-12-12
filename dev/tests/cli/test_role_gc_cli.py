"""#344: snapshot GC CLI is a thin client over the same GC endpoint as the API."""
from __future__ import annotations

from typer.testing import CliRunner

import anvil_cli.main as cli

runner = CliRunner()


def _invoke(monkeypatch, args):
    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "body": body,
                      "params": params})
        return {"role": "qa-role", "deleted": [], "counts": {"deleted": 0}}

    monkeypatch.setattr(cli, "_call", fake_call)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    return calls


def test_role_gc_posts_bounded_options_to_gc_endpoint(monkeypatch):
    calls = _invoke(monkeypatch, [
        "role", "gc", "qa-role", "--retention-days", "0", "--limit", "5",
        "--json"])

    assert calls == [{
        "method": "POST",
        "path": "/api/v1/roles/qa-role/versions/gc",
        "body": {"dry_run": False, "retention_days": 0, "limit": 5},
        "params": None,
    }]


def test_role_gc_dry_run_defaults_body(monkeypatch):
    calls = _invoke(monkeypatch, ["role", "gc", "qa-role", "--dry-run",
                                  "--json"])

    assert calls[0]["path"] == "/api/v1/roles/qa-role/versions/gc"
    assert calls[0]["body"] == {"dry_run": True}
