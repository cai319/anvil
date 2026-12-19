"""Delivery must not fail because a referenced ``--mcp-config`` file vanished."""
from __future__ import annotations

from types import SimpleNamespace

from anvil.services.delivery_queue import DeliveryQueueMixin
from anvil.services.runtime_process import ensure_mcp_config_files


def test_ensure_mcp_config_files_creates_missing_empty_config(tmp_path):
    target = tmp_path / "task-workspace" / ".mcp.json"
    created = ensure_mcp_config_files(
        ["--print", "--mcp-config", str(target), "--", "prompt"])
    assert created == [str(target)]
    assert target.read_text(encoding="utf-8") == '{"mcpServers": {}}\n'


def test_ensure_mcp_config_files_keeps_existing_and_skips_templates(tmp_path):
    target = tmp_path / ".mcp.json"
    target.write_text('{"mcpServers": {"x": {}}}\n', encoding="utf-8")
    assert ensure_mcp_config_files(["--mcp-config", str(target)]) == []
    assert "x" in target.read_text(encoding="utf-8")
    assert ensure_mcp_config_files(
        ["--mcp-config", "{{ workspace_path }}/.mcp.json"]) == []


def test_projection_files_present_detects_missing_mcp_json(tmp_path):
    item = SimpleNamespace(spec=SimpleNamespace(
        args_new=["--mcp-config", "{{ workspace_path }}/.mcp.json"],
        args_resume=[], workspace_path=str(tmp_path), cwd=str(tmp_path)))
    assert DeliveryQueueMixin._projection_files_present(item) is False
    (tmp_path / ".mcp.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
    assert DeliveryQueueMixin._projection_files_present(item) is True
