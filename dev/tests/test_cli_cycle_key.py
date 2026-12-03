"""v1.8x #227：CLI 只接受 canonical 执行坐标 flags。

在 CLI 公开接缝（命令参数 → 请求 payload/params）验证：``--cycle-id`` /
``--slice-id`` / ``--loop-item-id`` / ``--logical-step-id`` 正常发送 canonical
字段；legacy ``--slice`` 与 ``--cycle`` 已移除，退出码 2 并提示改用 canonical
flags，不会发出请求。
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
            return {"task_id": "T1", "cycle_key": "A",
                    "cursor": 0, "unread": 0, "items": []}
        if path.endswith("/me/inbox/commit"):
            return {"task_id": "T1", "cycle_key": "A", "cursor": 1}
        return {"ok": True}

    monkeypatch.setattr(cli, "_call", fake_call)
    return calls


@pytest.mark.parametrize(
    "argv",
    [
        ["task", "dispatch", "T1", "--to", "dev-role", "--cycle-id", "A", "msg"],
        ["task", "mention", "T1", "--to", "dev-role", "--cycle-id", "A", "hi"],
        ["inbox", "commit", "--up-to", "3", "--task", "T1", "--cycle-id", "A"],
    ],
    ids=["dispatch-cycle", "mention-cycle", "commit-cycle"],
)
def test_cycle_id_flag_sends_canonical_field(captured, argv):
    r = runner.invoke(cli.app, argv)
    assert r.exit_code == 0, r.output
    payload = captured[-1]["body"]
    assert payload["cycle_id"] == "A"
    assert "cycle_key" not in payload
    assert "slice_key" not in payload


@pytest.mark.parametrize(
    "argv,expected_payload",
    [
        (["task", "dispatch", "T1", "--to", "dev-role", "--slice-id", "S1",
          "--loop-item-id", "L1", "--logical-step-id", "impl", "msg"],
         {"slice_id": "S1", "loop_item_id": "L1", "logical_step_id": "impl"}),
        (["task", "mention", "T1", "--to", "dev-role", "--slice-id", "S1",
          "--loop-item-id", "L1", "--logical-step-id", "impl", "hi"],
         {"slice_id": "S1", "loop_item_id": "L1", "logical_step_id": "impl"}),
    ],
    ids=["dispatch", "mention"],
)
def test_canonical_coordinate_flags(captured, argv, expected_payload):
    r = runner.invoke(cli.app, argv)
    assert r.exit_code == 0, r.output
    payload = captured[-1]["body"]
    for key, value in expected_payload.items():
        assert payload[key] == value


@pytest.mark.parametrize(
    "argv",
    [
        ["task", "dispatch", "T1", "--to", "dev-role", "--slice", "A", "msg"],
        ["task", "mention", "T1", "--to", "dev-role", "--slice", "A", "hi"],
        ["inbox", "check", "--task", "T1", "--slice", "A"],
        ["inbox", "commit", "--up-to", "3", "--task", "T1", "--slice", "A"],
    ],
    ids=["dispatch", "mention", "inbox-check", "inbox-commit"],
)
def test_slice_alias_rejected_with_canonical_hint(captured, argv):
    r = runner.invoke(cli.app, argv)
    assert r.exit_code == 2, r.output
    text = r.output + (getattr(r, "stderr", "") or "")
    assert "--slice-id" in text or "--cycle-id" in text
    assert captured == []


@pytest.mark.parametrize(
    "argv",
    [
        ["task", "dispatch", "T1", "--to", "dev-role", "--cycle", "A", "msg"],
        ["task", "mention", "T1", "--to", "dev-role", "--cycle", "A", "hi"],
        ["inbox", "check", "--task", "T1", "--cycle", "A"],
        ["inbox", "commit", "--up-to", "3", "--task", "T1", "--cycle", "A"],
    ],
    ids=["dispatch", "mention", "inbox-check", "inbox-commit"],
)
def test_cycle_alias_rejected_with_cycle_id_hint(captured, argv):
    r = runner.invoke(cli.app, argv)
    assert r.exit_code == 2, r.output
    text = r.output + (getattr(r, "stderr", "") or "")
    assert "--cycle-id" in text
    assert captured == []


def test_inbox_check_accepts_cycle_id_and_prints_it(captured):
    r = runner.invoke(
        cli.app, ["inbox", "check", "--task", "T1", "--cycle-id", "A"])
    assert r.exit_code == 0, r.output
    params = captured[-1]["params"]
    assert params["cycle_id"] == "A"
    assert "cycle_key" not in params
    assert "A" in r.output


def test_inbox_check_accepts_slice_id(captured):
    r = runner.invoke(
        cli.app,
        ["inbox", "check", "--task", "T1", "--cycle-id", "A",
         "--slice-id", "S1"])
    assert r.exit_code == 0, r.output
    params = captured[-1]["params"]
    assert params["slice_id"] == "S1"


def test_inbox_check_renders_cycle_from_cycle_key_only(monkeypatch):
    """CLI 只读响应里的 cycle_key 标签，不参与请求输入。"""
    def fake_call(method, path, body=None, params=None):
        assert path.endswith("/me/inbox")
        return {"unread": 0, "cursor": 0, "cycle_key": "A", "items": []}

    monkeypatch.setattr(cli, "_call", fake_call)
    r = runner.invoke(cli.app, ["inbox", "check", "--task", "T1"])
    assert r.exit_code == 0, r.output
    assert "迭代 A" in r.output


def test_step_show_renders_cycle_from_cycle_key_only(monkeypatch):
    """step show 只用响应里的 cycle_key 标签渲染 cycle 信息。"""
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
