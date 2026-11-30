"""T45（#102）rename migrate：CLI 优先 ``--cycle``，保留 ``--slice`` 别名。

在 CLI 公开接缝（命令参数 → 请求 payload/params）验证：``--cycle`` 与旧
``--slice`` 都能用，二者都把请求里的 cycle 表达为 ``cycle_key``。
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
        if path.endswith("/me/inbox"):
            return {"task_id": "T1", "cycle_key": "A", "slice_key": "A",
                    "cursor": 0, "unread": 0, "items": []}
        if path.endswith("/me/inbox/commit"):
            return {"task_id": "T1", "cycle_key": "A", "slice_key": "A",
                    "cursor": 1}
        return {"ok": True}

    monkeypatch.setattr(cli, "_call", fake_call)
    return calls


def test_task_dispatch_accepts_cycle_flag(captured):
    r = runner.invoke(cli.app, [
        "task", "dispatch", "T1", "--to", "dev-role", "--cycle", "A", "msg"])
    assert r.exit_code == 0, r.output
    payload = captured[-1]["body"]
    assert payload["cycle_key"] == "A"
    assert "slice_key" not in payload


def test_task_dispatch_slice_is_alias_for_cycle(captured):
    r = runner.invoke(cli.app, [
        "task", "dispatch", "T1", "--to", "dev-role", "--slice", "A", "msg"])
    assert r.exit_code == 0, r.output
    payload = captured[-1]["body"]
    assert payload["cycle_key"] == "A"
    assert "slice_key" not in payload


def test_task_mention_prefers_cycle_key(captured):
    r = runner.invoke(cli.app, [
        "task", "mention", "T1", "--to", "dev-role", "--cycle", "A", "hi"])
    assert r.exit_code == 0, r.output
    payload = captured[-1]["body"]
    assert payload["cycle_key"] == "A"
    assert "slice_key" not in payload


def test_inbox_check_accepts_cycle_and_prints_it(captured):
    r = runner.invoke(cli.app, ["inbox", "check", "--task", "T1", "--cycle", "A"])
    assert r.exit_code == 0, r.output
    params = captured[-1]["params"]
    assert params["cycle_key"] == "A"
    assert "slice_key" not in params
    assert "A" in r.output


def test_inbox_commit_slice_alias_maps_to_cycle_key(captured):
    r = runner.invoke(cli.app, [
        "inbox", "commit", "--up-to", "3", "--task", "T1", "--slice", "A"])
    assert r.exit_code == 0, r.output
    payload = captured[-1]["body"]
    assert payload["cycle_key"] == "A"
    assert "slice_key" not in payload


def test_inbox_check_renders_cycle_from_cycle_key_only(monkeypatch):
    """Contract（T46）：CLI 只读 cycle_key，响应里没有旧 slice_key 也能显示迭代。"""
    def fake_call(method, path, body=None, params=None):
        assert path.endswith("/me/inbox")
        return {"unread": 0, "cursor": 0, "cycle_key": "A", "items": []}

    monkeypatch.setattr(cli, "_call", fake_call)
    r = runner.invoke(cli.app, ["inbox", "check", "--task", "T1"])
    assert r.exit_code == 0, r.output
    assert "迭代 A" in r.output


def test_step_show_renders_cycle_from_cycle_key_only(monkeypatch):
    """Contract（T46）：step show 只用 cycle_key 渲染 cycle 信息。"""
    def fake_call(method, path, body=None, params=None):
        return {
            "id": "WF-1", "status": "running", "updated_at": "t",
            "steps": [{
                "step_id": "S1", "status": "pending", "role_slug": "dev",
                "title": "任务", "cycle_key": "A",
            }],
        }

    monkeypatch.setattr(cli, "_call", fake_call)
    r = runner.invoke(cli.app, ["step", "show", "WF-1"])
    assert r.exit_code == 0, r.output
    assert "cycle=A" in r.output
