"""L3 CLI 契约：``anvil task deliverable add|list|update|remove`` → 交付件端点。

在 CLI 公开接缝（命令参数 → 请求 method/path/body）验证，不启动真实后端。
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
        return {"ok": True, "id": "dlv_1"}

    monkeypatch.setattr(cli, "_call", fake_call)
    return calls


def test_deliverable_add_maps_path_to_post(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "add", "T1", "--title", "最终报告",
        "--description", "含结论", "--path", "work/report.md"])
    assert r.exit_code == 0, r.output
    call = captured[-1]
    assert call["method"] == "POST"
    assert call["path"] == "/api/v1/tasks/T1/deliverables"
    assert call["body"] == {
        "kind": "file", "title": "最终报告", "description": "含结论",
        "ref": "work/report.md",
    }


def test_deliverable_add_url_sets_url_kind(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "add", "T1", "--title", "外部文档",
        "--url", "https://example.com/doc"])
    assert r.exit_code == 0, r.output
    body = captured[-1]["body"]
    assert body["kind"] == "url"
    assert body["ref"] == "https://example.com/doc"


def test_deliverable_add_artifact_keeps_explicit_kind(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "add", "T1", "--title", "构建产物",
        "--path", "build/pkg.whl", "--kind", "artifact"])
    assert r.exit_code == 0, r.output
    body = captured[-1]["body"]
    assert body["kind"] == "artifact"
    assert body["ref"] == "build/pkg.whl"


def test_deliverable_add_requires_path_or_url(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "add", "T1", "--title", "缺 ref"])
    assert r.exit_code == 2, r.output
    assert not captured


def test_deliverable_list_maps_to_get(captured):
    r = runner.invoke(cli.app, ["task", "deliverable", "list", "T1"])
    assert r.exit_code == 0, r.output
    call = captured[-1]
    assert call["method"] == "GET"
    assert call["path"] == "/api/v1/tasks/T1/deliverables"


def test_deliverable_update_maps_to_patch(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "update", "T1", "--id", "dlv_1",
        "--title", "新标题", "--description", "新说明"])
    assert r.exit_code == 0, r.output
    call = captured[-1]
    assert call["method"] == "PATCH"
    assert call["path"] == "/api/v1/tasks/T1/deliverables/dlv_1"
    assert call["body"] == {"title": "新标题", "description": "新说明"}


def test_deliverable_add_links_finding(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "add", "T1", "--title", "PoC 脚本",
        "--path", "poc/repro.py", "--finding", "F-123"])
    assert r.exit_code == 0, r.output
    body = captured[-1]["body"]
    assert body["finding_id"] == "F-123"
    assert body["ref"] == "poc/repro.py"


def test_deliverable_update_links_finding(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "update", "T1", "--id", "dlv_1",
        "--finding", "F-123"])
    assert r.exit_code == 0, r.output
    call = captured[-1]
    assert call["method"] == "PATCH"
    assert call["body"] == {"finding_id": "F-123"}


def test_deliverable_update_no_finding_clears_link(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "update", "T1", "--id", "dlv_1", "--no-finding"])
    assert r.exit_code == 0, r.output
    assert captured[-1]["body"] == {"finding_id": None}


def test_deliverable_finding_and_no_finding_conflict(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "update", "T1", "--id", "dlv_1",
        "--finding", "F-123", "--no-finding"])
    assert r.exit_code == 2, r.output
    assert not captured


def test_deliverable_remove_maps_to_delete(captured):
    r = runner.invoke(cli.app, [
        "task", "deliverable", "remove", "T1", "--id", "dlv_1"])
    assert r.exit_code == 0, r.output
    call = captured[-1]
    assert call["method"] == "DELETE"
    assert call["path"] == "/api/v1/tasks/T1/deliverables/dlv_1"
