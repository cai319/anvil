"""T39：调度 busy/queued 谓词、last-mention 扫描、环境变量解析各只有一处。

这些是跨 scheduler / graph / api 共享的小工具；直接测公共函数的行为，
确保合并后调用方仍看到完全一致的判断结果。
"""
from __future__ import annotations

from anvil import config
from anvil.services import daemon
from anvil.services import tasks as tasks_service


def test_is_busy_or_queued_matches_alive_and_busy_or_nonempty_queue():
    assert daemon.is_busy_or_queued(
        {"alive": True, "status": "busy", "queue_len": 0}) is True
    assert daemon.is_busy_or_queued(
        {"alive": True, "status": "idle", "queue_len": 2}) is True
    # 活着但空闲且无排队 → 不忙
    assert daemon.is_busy_or_queued(
        {"alive": True, "status": "idle", "queue_len": 0}) is False
    # 进程已死 → 即使标注 busy / 有排队也不算忙
    assert daemon.is_busy_or_queued(
        {"alive": False, "status": "busy", "queue_len": 3}) is False
    assert daemon.is_busy_or_queued({}) is False


def test_last_mention_index_returns_last_own_mention_only():
    timeline = [
        {"kind": "comment", "role": "a", "payload": {"body": "hi"}},
        {"kind": "mention", "role": "a", "payload": {"target": "b"}},
        {"kind": "mention", "role": "b", "payload": {"target": "a"}},
        {"kind": "mention", "role": "a", "payload": {"target": "c"}},
    ]
    assert tasks_service.last_mention_index(timeline, "a") == 3
    assert tasks_service.last_mention_index(timeline, "b") == 2
    assert tasks_service.last_mention_index(timeline, "z") is None
    assert tasks_service.last_mention_index([], "a") is None


def test_onboarding_enabled_reads_env_at_call_time(monkeypatch):
    monkeypatch.delenv("ANVIL_ONBOARDING", raising=False)
    assert config.onboarding_enabled() is True
    monkeypatch.setenv("ANVIL_ONBOARDING", "0")
    assert config.onboarding_enabled() is False
    monkeypatch.setenv("ANVIL_ONBOARDING", "1")
    assert config.onboarding_enabled() is True


def test_test_auth_enabled_reads_env_at_call_time(monkeypatch):
    monkeypatch.setenv("ANVIL_TEST_AUTH", "1")
    assert config.test_auth_enabled() is True
    monkeypatch.setenv("ANVIL_TEST_AUTH", "0")
    assert config.test_auth_enabled() is False


def test_task_workspaces_root_prefers_env_then_current_data_dir(
        monkeypatch, tmp_path):
    monkeypatch.setenv("ANVIL_TASK_WORKSPACES_DIR", str(tmp_path / "ws"))
    assert config.task_workspaces_root() == tmp_path / "ws"
    monkeypatch.delenv("ANVIL_TASK_WORKSPACES_DIR", raising=False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    assert config.task_workspaces_root() == tmp_path / "data" / "task-workspaces"


def test_platform_factory_supports_linux_posix_manager(monkeypatch):
    from anvil.platform import factory

    monkeypatch.setattr(factory.platform, "system", lambda: "Linux")
    pm, store = factory._make()
    assert pm is not None
    assert store is not None
