"""Ticket #335: suite freeze is identical from API and CLI.

The CLI stays a thin HTTP client and uses the same freeze endpoint as the API,
so both surfaces produce the same frozen digest.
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
        if method == "GET":
            return {"suites": []}
        return {"suite_id": "s1", "digest": "sha256:abc"}

    monkeypatch.setattr(cli, "_call", fake_call)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    return calls


def test_rsi_suite_status_maps_to_the_status_endpoint(monkeypatch):
    calls = _invoke(monkeypatch, ["rsi", "suite", "--json"])

    assert calls == [{
        "method": "GET",
        "path": "/api/v1/rsi/suite/status",
        "body": None,
        "params": None,
    }]


def test_rsi_suite_freeze_uses_the_api_freeze_endpoint(monkeypatch):
    calls = _invoke(
        monkeypatch, ["rsi", "suite", "--suite", "s1", "--freeze", "--json"])

    assert calls == [{
        "method": "POST",
        "path": "/api/v1/rsi/suite/freeze",
        "body": None,
        "params": {"suite_id": "s1"},
    }]


def test_rsi_suite_freeze_requires_a_suite_id(monkeypatch):
    monkeypatch.setattr(cli, "_call", lambda *a, **k: {})
    result = runner.invoke(cli.app, ["rsi", "suite", "--freeze"])
    assert result.exit_code != 0
