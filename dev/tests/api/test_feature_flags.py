"""工具页功能开关：默认值、人工修改、恢复默认、持久化。"""
from __future__ import annotations

from anvil import config
from anvil.db import connect
from anvil.services import features
from tests.conftest import API, auth_headers, human_headers


async def test_feature_flags_default_toggle_and_reset(client):
    data = (await client.get(f"{API}/features", headers=auth_headers())).json()
    flags = {item["key"]: item for item in data["flags"]}
    dispatch = flags["dispatch_auto_from_mention"]
    assert dispatch["default"] is False
    assert dispatch["category"] == "collaboration"
    assert dispatch["value"] is False
    capture = flags["experience_capture"]
    assert capture["value"] is True
    assert capture["default"] is True
    assert capture["overridden"] is False

    try:
        changed = await client.put(
            f"{API}/features/experience_capture",
            json={"value": False}, headers=human_headers())
        assert changed.status_code == 200
        body = changed.json()
        assert body["value"] is False
        assert body["overridden"] is True

        listed = (await client.get(
            f"{API}/features", headers=human_headers())).json()["flags"]
        assert next(item for item in listed
                    if item["key"] == "experience_capture")["value"] is False
    finally:
        reset = await client.delete(
            f"{API}/features/experience_capture", headers=human_headers())
        assert reset.status_code == 200
        assert reset.json()["value"] is True
        assert reset.json()["overridden"] is False

    missing = await client.put(
        f"{API}/features/not-a-flag", json={"value": True},
        headers=human_headers())
    assert missing.status_code == 404


def test_role_evaluation_ui_flag_defaults_off(tmp_path):
    """Phase 2 read-only UI ships dark unless explicitly enabled."""
    conn = connect(str(tmp_path / "flags.db"))
    try:
        flags = {flag["key"]: flag for flag in features.list_flags(conn)}
        flag = flags["role_evaluation_ui"]
        assert flag["default"] is False
        assert flag["value"] is False
        assert flag["category"] == "evolution"
    finally:
        conn.close()


def test_role_evaluation_human_flag_defaults_off(tmp_path):
    """Phase 3 calibration ships dark; the read-only UI is independent."""
    conn = connect(str(tmp_path / "flags.db"))
    try:
        flags = {flag["key"]: flag for flag in features.list_flags(conn)}
        flag = flags["role_evaluation_human"]
        assert flag["default"] is False
        assert flag["value"] is False
        assert flag["category"] == "evolution"
    finally:
        conn.close()


async def test_acceptance_step_flag_is_removed(client):
    """#481: accepts_task dual path and its flag are removed."""
    removed = await client.put(
        f"{API}/features/acceptance_step",
        json={"value": True}, headers=human_headers())
    assert removed.status_code == 410, removed.text
    assert removed.json()["detail"]["error"] == "feature_flag_removed"


def test_flag_override_persists_across_apply(tmp_path, monkeypatch):
    conn = connect(str(tmp_path / "features.db"))
    try:
        monkeypatch.setattr(config, "EXPERIENCE_CAPTURE_ENABLED", True)
        features.set_flag(conn, "experience_capture", False, actor="human")
        # 模拟重启：config 先回到 env 默认，再从 settings 应用用户覆盖。
        monkeypatch.setattr(config, "EXPERIENCE_CAPTURE_ENABLED", True)
        features.apply_overrides(conn)
        assert config.EXPERIENCE_CAPTURE_ENABLED is False

        features.reset_flag(conn, "experience_capture", actor="human")
        assert config.EXPERIENCE_CAPTURE_ENABLED is True
        assert next(
            item for item in features.list_flags(conn)
            if item["key"] == "experience_capture"
        )["overridden"] is False
    finally:
        conn.close()


async def test_toggling_back_to_default_clears_override(client):
    """把开关切回默认值即恢复默认，不再保留“已覆盖”状态。"""
    flags = (await client.get(f"{API}/features", headers=auth_headers())).json()["flags"]
    capture = next(item for item in flags if item["key"] == "experience_capture")
    assert capture["default"] is True
    changed = await client.put(
        f"{API}/features/experience_capture",
        json={"value": False}, headers=human_headers())
    assert changed.status_code == 200
    assert changed.json()["overridden"] is True

    restored = await client.put(
        f"{API}/features/experience_capture",
        json={"value": True}, headers=human_headers())
    assert restored.status_code == 200
    body = restored.json()
    assert body["value"] is True
    assert body["overridden"] is False
    listed = (await client.get(f"{API}/features", headers=human_headers())).json()["flags"]
    assert next(item for item in listed
                if item["key"] == "experience_capture")["overridden"] is False


async def test_removed_feature_flag_returns_actionable_gone(client):
    removed = await client.put(
        f"{API}/features/dispatch_circuit_breaker",
        json={"value": True}, headers=human_headers())
    assert removed.status_code == 410
    detail = removed.json()["detail"]
    assert detail["error"] == "feature_flag_removed"
    assert "v1.88.0" in detail["message"]

    missing = await client.put(
        f"{API}/features/not-a-flag", json={"value": True},
        headers=human_headers())
    assert missing.status_code == 404
    assert "not found" in missing.json()["detail"]
    assert "registered flags" in missing.json()["detail"]


async def test_feature_group_atomic(client):
    url = f"{API}/features"
    keys = ["experience_capture", "task_knowledge"]
    before = (await client.get(url, headers=human_headers())).json()["flags"]
    values = {f["key"]: f["value"] for f in before}
    value = not values[keys[0]]
    bad = await client.put(url, headers=human_headers(), json={"keys": keys + ["unknown"], "value": value})
    assert bad.status_code == 404
    assert before == (await client.get(url, headers=human_headers())).json()["flags"]
    try:
        res = await client.put(url, headers=human_headers(), json={"keys": keys, "value": value})
        assert [f["value"] for f in res.json()["flags"] if f["key"] in keys] == [value, value]
    finally:
        for key in keys:
            await client.put(f"{url}/{key}", headers=human_headers(), json={"value": values[key]})
