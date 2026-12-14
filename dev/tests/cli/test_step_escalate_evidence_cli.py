"""``anvil step decide/escalate --evidence-file`` forwards parsed evidence to the API."""
from __future__ import annotations

import json

from typer.testing import CliRunner

import anvil_cli.main as cli

runner = CliRunner()


def test_step_escalate_passes_evidence_file(monkeypatch, tmp_path):
    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "body": body,
                      "params": params})
        return {"ok": True}

    monkeypatch.setattr(cli, "_call", fake_call)
    evidence_file = tmp_path / "evidence.json"
    evidence_file.write_text(
        json.dumps([{"kind": "test", "ref": "pytest"}]), encoding="utf-8")

    r = runner.invoke(cli.app, [
        "step", "escalate", "WF-1", "D1", "--reason", "附本步骤新鲜证据",
        "--evidence-file", str(evidence_file)])
    assert r.exit_code == 0, r.output
    call = calls[-1]
    assert call["method"] == "POST"
    assert call["path"] == "/api/v1/workflows/WF-1/steps/D1/escalate"
    assert call["body"]["evidence"] == [{"kind": "test", "ref": "pytest"}]
    assert call["body"]["reason"] == "附本步骤新鲜证据"


def test_step_escalate_rejects_non_array_evidence(monkeypatch, tmp_path):
    calls: list[dict] = []

    def fake_call(*args, **kwargs):
        calls.append(args)
        return {"ok": True}

    monkeypatch.setattr(cli, "_call", fake_call)
    evidence_file = tmp_path / "evidence.json"
    evidence_file.write_text(json.dumps({"kind": "test"}), encoding="utf-8")

    r = runner.invoke(cli.app, [
        "step", "escalate", "WF-1", "D1", "--reason", "x",
        "--evidence-file", str(evidence_file)])
    assert r.exit_code == 2, r.output
    assert calls == []


def test_step_decide_passes_evidence_file(monkeypatch, tmp_path):
    calls: list[dict] = []

    def fake_call(method, path, body=None, params=None):
        calls.append({"method": method, "path": path, "body": body,
                      "params": params})
        return {"ok": True}

    monkeypatch.setattr(cli, "_call", fake_call)
    evidence_file = tmp_path / "evidence.json"
    evidence_file.write_text(
        json.dumps([{"kind": "test", "ref": "pytest"}]), encoding="utf-8")

    r = runner.invoke(cli.app, [
        "step", "decide", "WF-1", "D1", "--approve",
        "--feedback", "附本步骤新鲜证据后通过",
        "--evidence-file", str(evidence_file)])
    assert r.exit_code == 0, r.output
    call = calls[-1]
    assert call["method"] == "POST"
    assert call["path"] == "/api/v1/workflows/WF-1/steps/D1/decide"
    assert call["body"]["evidence"] == [{"kind": "test", "ref": "pytest"}]
    assert call["body"]["approve"] is True
