"""角色绑定运行时：保留其它定义、权限边界。"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, auth_headers, human_headers, role_payload, runtime_payload  # noqa: E402


async def test_update_role_runtime_preserves_definition(client):
    await client.post(f"{API}/runtimes", json=runtime_payload("rt-a"), headers=auth_headers())
    await client.post(f"{API}/runtimes", json=runtime_payload("rt-b"), headers=auth_headers())
    payload = role_payload("dev", runtime={"id": "rt-a"},
                           system_prompt="keep me", responsibilities=["x"])
    r = await client.post(f"{API}/roles", json=payload, headers=auth_headers())
    assert r.status_code == 201, r.text

    r = await client.put(f"{API}/roles/dev/runtime", headers=human_headers(), json={"id": "rt-b"})
    assert r.status_code == 200, r.text
    definition = r.json()["definition"]
    assert definition["runtime"]["id"] == "rt-b"
    assert definition["system_prompt"] == "keep me"
    assert definition["responsibilities"] == ["x"]


async def test_role_runtime_fallback_keeps_current_slice(client, app):
    """daemon 未启用时，DB 里的 current_context_key 仍要投影为 task/slice。"""
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("dev"), headers=auth_headers())
    now = now_iso()
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO role_sessions "
            "(role_slug, session_id, status, updated_at, current_task_id, "
            " current_run_id, current_step_id, current_context_key, current_slice_key) "
            "VALUES ('dev','',?,?,?,?,?,?,?)",
            ("dead", now, "T-CTX", "R-CTX", "S1",
             "T-CTX::slice::auth", "auth"))
        conn.commit()
    finally:
        conn.close()

    r = await client.get(f"{API}/roles/dev/runtime", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["current_cycle_key"] == "auth"
    assert body["context_task_id"] == "T-CTX"
    assert body["context_cycle_key"] == "auth"
    assert "current_slice_key" not in body
    assert "context_slice_key" not in body
    assert body["context_key"] == "T-CTX::slice::auth"


async def test_role_runtime_active_subagents_expose_cycle_only(client, monkeypatch):
    """#181 contract：runtime active_subagents[] 不回吐 legacy slice_key。"""
    from anvil.services import daemon as daemon_service

    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("dev"), headers=auth_headers())

    class _Mgr:
        enabled = True

        def status(self, slug):
            return {
                "alive": True, "status": "busy", "pid": 1,
                "current_task_id": None, "current_run_id": None,
                "current_step_id": None, "context_task_id": None,
                "queue_len": 0, "switching": False, "queue": [],
                "active_subagents": [{
                    "tool_use_id": "tu-1", "tool_name": "Task",
                    "subagent_type": "Explore", "status": "running",
                    "cycle_key": "A", "step_id": "S1",
                }],
            }

    monkeypatch.setattr(daemon_service, "get_manager", lambda: _Mgr())
    r = await client.get(f"{API}/roles/dev/runtime", headers=human_headers())
    assert r.status_code == 200, r.text
    sub = r.json()["active_subagents"][0]
    assert sub["cycle_key"] == "A"
    assert "slice_key" not in sub


async def test_update_role_runtime_rejects_unknown(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("dev"), headers=auth_headers())
    r = await client.put(f"{API}/roles/dev/runtime", headers=human_headers(),
                         json={"id": "nope"})
    assert r.status_code == 404


async def test_update_role_runtime_requires_human(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("dev"), headers=auth_headers())
    r = await client.put(f"{API}/roles/dev/runtime", headers=auth_headers("pm"),
                         json={"id": "claude-code"})
    assert r.status_code == 403


async def test_model_binding_and_default(client):
    from anvil.services.roles import model_args
    await client.post(f"{API}/runtimes", json=runtime_payload("codex-cli"), headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload("dev"), headers=auth_headers())
    url = f"{API}/roles/dev/runtime"
    for model in ("--bad", "foo bar", 12):
        res = await client.put(url, headers=human_headers(), json={"id": "codex-cli", "model": model})
        assert res.status_code == 422
    for model in ("model-v2", ""):
        res = await client.put(url, headers=human_headers(), json={"id": "codex-cli", "model": model})
        rt = res.json()["definition"]["runtime"]
        args = model_args("codex-cli", rt, ["exec", "prompt"])
        assert args == ["exec", *(["--model", model] if model else []), "prompt"]
    assert model_args("claude-code", {"model": "opus"}, ["--resume"]) == ["--model", "opus", "--resume"]


async def test_local_runtime_models(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    cache = tmp_path / "models_cache.json"
    cache.write_text('{"models":[{"slug":"v3","visibility":"list"},{"slug":"v3"},'
                     '{"slug":"private","visibility":"hide"},{"slug":"--bad"},null]}')
    await client.post(f"{API}/runtimes", json=runtime_payload("codex-cli"), headers=auth_headers())
    url = f"{API}/runtimes/codex-cli/models"
    assert (await client.get(url, headers=human_headers())).json() == ["v3"]
    cache.write_text("{")
    assert (await client.get(url, headers=human_headers())).json() == []
    assert (await client.get(f"{API}/runtimes/unknown/models", headers=human_headers())).status_code == 404


def test_runtime_model_allowlist(tmp_path, monkeypatch):
    from anvil.services.runtime_models import model_choices

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text('{"availableModels":["opus"],"model":"other"}')
    assert model_choices("claude-code", {"models": ["another"]}) == ["opus"]
    assert model_choices("other", {}) == []
