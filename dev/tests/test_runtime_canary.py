"""P0-A：运行时环境金丝雀、五元键缓存、派发前拒绝。

真实 CLI 一律用 fake adapter/backend；只有显式 opt-in 才跑真模型调用。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from anvil import config
from anvil.db import connect
from anvil.sandbox import canary
from anvil.services import runtime as runtime_service
from anvil.services import sandbox as sandbox_service


class FakeProc:
    returncode = 0

    def __init__(self, raw: bytes = b'{"type":"result"}\n'):
        self.raw = raw

    def communicate(self, timeout=None):
        return self.raw, None

    def poll(self):
        return self.returncode


class FakeBackend:
    name = "fake-sbx"

    def __init__(self, raw: bytes = b'{"type":"result"}\n'):
        self.requests = []
        self.raw = raw

    def spawn_stdio(self, req):
        self.requests.append(req)
        return SimpleNamespace(popen=FakeProc(self.raw))

    def kill(self, proc, *, graceful=True):
        return None


class FakeAdapter:
    runtime_id = "claude-code"

    def __init__(self, ok: bool = True):
        self.ok = ok
        self.version = "1.0.0"
        self.verifications = 0

    def cli_version(self, executable, definition):
        return self.version

    def command(self, executable, *, nonce, definition=None):
        return ["fake-runtime", nonce]

    def verify(self, probe_dir, nonce, output, returncode):
        self.verifications += 1
        return self.ok, "fake canary ok" if self.ok else "fake canary failed"


@pytest.fixture(autouse=True)
def _reset_sandbox_backend():
    """enforce 模式下 runtime_dispatch_guard 会初始化全局后端；用后清掉，避免跨测试泄漏。"""
    yield
    sandbox_service.reset_for_tests(None)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_MODE", "enforce")
    monkeypatch.setattr(config, "SANDBOX_ENABLED", True)
    c = connect(str(tmp_path / "canary.db"))
    runtime_service.register(
        c, id="claude-code", display_name="Claude Code",
        executable_path="/bin/echo", status="ready", capabilities={})
    yield c
    c.close()


def _run(conn, adapter, backend, **kw):
    return canary.run_canary(
        conn, "claude-code", adapter=adapter, backend=backend, **kw)


def test_canary_uses_five_part_cache_key(conn, monkeypatch):
    adapter = FakeAdapter()
    backend = FakeBackend()
    first = _run(conn, adapter, backend)
    assert first["ok"] is True
    assert first["cached"] is False
    second = _run(conn, adapter, backend)
    assert second["ok"] is True and second["cached"] is True
    assert adapter.verifications == 1          # 同键不重跑

    adapter.version = "2.0.0"
    third = _run(conn, adapter, backend)
    assert third["cli_version"] == "2.0.0"
    assert third["cached"] is False and adapter.verifications == 2

    monkeypatch.setattr(config, "SANDBOX_STANDARD_RSS_MIB", 2048)
    fourth = _run(conn, adapter, backend)
    assert fourth["cached"] is False and adapter.verifications == 3

    other_backend = FakeBackend()
    other_backend.name = "other-sbx"
    fifth = _run(conn, adapter, other_backend)
    assert fifth["cached"] is False and adapter.verifications == 4

    monkeypatch.setattr(canary, "os_tag", lambda: "OtherOS-9")
    sixth = _run(conn, adapter, other_backend)
    assert sixth["cached"] is False and adapter.verifications == 5


def test_canary_failure_is_cached_and_force_reruns(conn):
    adapter = FakeAdapter(ok=False)
    backend = FakeBackend()
    first = _run(conn, adapter, backend)
    assert first["ok"] is False and first["detail"] == "fake canary failed"
    second = _run(conn, adapter, backend)
    assert second["ok"] is False and second["cached"] is True
    assert adapter.verifications == 1
    forced = _run(conn, adapter, backend, force=True)
    assert forced["ok"] is False and forced["cached"] is False
    assert adapter.verifications == 2


def test_canary_env_matches_role_contract_and_strips_agent_shell(conn):
    """从 agent shell 启动时，金丝雀必须复用角色环境契约。"""
    adapter = FakeAdapter()
    backend = FakeBackend()
    inherited = {
        "CLAUDECODE": "1",
        "CLAUDE_CODE_CHILD_NOTES_DIR": "/private/tmp/claude-501/x",
        "CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/cc.sock",
        "CLAUDE_CODE_SESSION_ID": "uuid",
        "CLAUDE_PID": "123",
        "XDG_RUNTIME_DIR": "/run/user/501",
        "ANTHROPIC_AUTH_TOKEN": "model-token",
        "ANVIL_TOKEN": "human-token-must-not-leak",
        "PATH": "/usr/bin:/bin",
    }
    result = _run(conn, adapter, backend, env_base=inherited)
    assert result["ok"] is True
    req = backend.requests[0]
    env = req.env
    for key in ("CLAUDECODE", "CLAUDE_CODE_CHILD_NOTES_DIR",
                "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_SESSION_ID",
                "CLAUDE_PID"):
        assert key not in env
    assert "ANVIL_TOKEN" not in env
    assert env["ANTHROPIC_AUTH_TOKEN"] == "model-token"
    assert env["CLAUDE_CODE_TMPDIR"] == env["TMPDIR"]
    assert env["CLAUDE_CODE_TMPDIR"].startswith(str(req.workspace_path))
    assert env["HOME"].startswith(str(req.workspace_path))


def test_real_adapter_command_forces_bash_tool():
    adapter = canary.ClaudeCodeCanaryAdapter()
    args = adapter.command("/opt/claude", nonce="abc123")
    assert args[0] == "-p"
    assert "/opt/claude" not in args
    assert "-p" in args
    assert "--allowedTools" in args
    assert args[args.index("--allowedTools") + 1] == "Bash"
    prompt = args[args.index("-p") + 1]
    assert "Bash tool" in prompt
    assert "anvil-canary-abc123" in prompt


def test_claude_adapter_only_accepts_actual_bash_side_effect(tmp_path):
    adapter = canary.ClaudeCodeCanaryAdapter()
    ok, detail = adapter.verify(tmp_path, "abc123", "CANARY_OK", 0)
    assert ok is False
    assert "Bash tool did not run" in detail
    (tmp_path / "anvil-canary-abc123").write_text("abc123", encoding="utf-8")
    ok, detail = adapter.verify(tmp_path, "abc123", "", 0)
    assert ok is True


def test_host_unsafe_is_not_evidence(conn, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_MODE", "host-unsafe")
    backend = FakeBackend()
    result = _run(conn, FakeAdapter(), backend)
    assert result["ok"] is False and result["skipped"] is True
    assert "host-unsafe" in result["detail"]
    assert backend.requests == []


def test_runtime_without_adapter_is_unavailable(conn):
    runtime_service.register(
        conn, id="gemini-cli", display_name="Gemini",
        executable_path="/bin/echo", status="ready", capabilities={})
    result = canary.run_canary(conn, "gemini-cli", backend=FakeBackend())
    assert result["ok"] is False
    assert "适配器" in result["detail"]


def test_dispatch_guard_refuses_unavailable_runtime(conn, monkeypatch):
    monkeypatch.setattr(
        canary, "run_canary",
        lambda *a, **kw: {"ok": False, "detail": "EPERM mkdir claude-501",
                          "key_parts": {"os": "Darwin-1", "sandbox_backend": "seatbelt"}})
    ok, message = sandbox_service.runtime_dispatch_guard(conn, role_slug="dev")
    assert ok is False
    assert "EPERM" in message
    assert "self-check --force" in message


def test_dispatch_guard_allows_host_unsafe_for_tests(conn, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_MODE", "host-unsafe")
    ok, message = sandbox_service.runtime_dispatch_guard(conn, role_slug="dev")
    assert ok is True and message == ""


def test_capability_matrix_exposes_cached_failure(conn, monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(sandbox_service, "get_backend", lambda: backend)
    result = _run(conn, FakeAdapter(ok=False), backend)
    assert result["ok"] is False
    matrix = sandbox_service.capability_matrix(conn)
    assert "claude-code" in matrix["unavailable"]
    entry = next(r for r in matrix["runtimes"] if r["runtime_id"] == "claude-code")
    assert entry["canary"]["detail"] == "fake canary failed"


def test_upgrade_env_contract_invalidates_frozen_policy_canary_cache(conn, monkeypatch):
    """#144：升级后恢复的 run 带着旧冻结策略，也必须重跑 canary，不得复用旧证据。

    run 在停机前创建时把 ``sandbox_policy``（含 policy_digest）冻结进快照；升级后
    代码的环境契约版本变化，但恢复的 run 仍解析出旧 digest。金丝雀缓存键必须包含
    运行时代码当前的环境契约版本，才能让这第一个恢复 run 拿到当前版本的结果。
    """
    adapter = FakeAdapter()
    backend = FakeBackend()
    frozen = canary.resolve_for_run({}, None)  # 升级前创建 run 时冻结的策略
    first = _run(conn, adapter, backend, policy=frozen)
    assert first["cached"] is False
    assert adapter.verifications == 1

    # 模拟升级：运行时环境契约版本变化；恢复的 run 仍复用旧冻结策略。
    monkeypatch.setattr(canary, "ENV_CONTRACT_VERSION", "next-contract-rev",
                        raising=False)
    second = _run(conn, adapter, backend, policy=frozen)
    assert second["cached"] is False, "旧环境契约版本的 canary 证据不得被复用"
    assert adapter.verifications == 2
    assert second["key_parts"]["env_contract"] == "next-contract-rev"

    # 同一版本的后续检查仍应命中缓存，避免每次调度都消耗模型调用。
    third = _run(conn, adapter, backend, policy=frozen)
    assert third["cached"] is True
    assert adapter.verifications == 2


def test_dispatch_guard_reruns_canary_after_env_contract_upgrade(conn, monkeypatch):
    """升级后的首个恢复 run 在派发门禁处得到当前环境契约版本的 canary 结果。"""
    adapter = FakeAdapter()
    backend = FakeBackend()
    monkeypatch.setattr(canary, "adapter_for", lambda runtime_id: adapter)
    monkeypatch.setattr(sandbox_service, "get_backend", lambda: backend)
    frozen = canary.resolve_for_run({}, None)

    ok, message = sandbox_service.runtime_dispatch_guard(
        conn, runtime_id="claude-code", policy=frozen)
    assert ok, message
    assert adapter.verifications == 1

    monkeypatch.setattr(canary, "ENV_CONTRACT_VERSION", "next-contract-rev",
                        raising=False)
    ok, message = sandbox_service.runtime_dispatch_guard(
        conn, runtime_id="claude-code", policy=frozen)
    assert ok, message
    assert adapter.verifications == 2, "升级后恢复的 run 必须重跑金丝雀"


def test_codex_adapter_is_registered():
    adapter = canary.adapter_for("codex-cli")
    assert isinstance(adapter, canary.CodexCanaryAdapter)


def test_codex_command_uses_yaml_canary_args():
    adapter = canary.CodexCanaryAdapter()
    args = adapter.command(
        "/bin/codex", nonce="abc123",
        definition={"canary": {"args": ["exec", "--json", "{{ prompt }}"]}})
    assert args[:2] == ["exec", "--json"]
    assert "abc123" in args[-1]
    assert "{{" not in args[-1]


def test_codex_marker_command_uses_powershell_on_windows():
    """#309：Windows 上 Codex 的 shell 工具是 PowerShell，没有 printf。"""
    cmd = canary.marker_command("abc123", system="Windows")
    assert "Set-Content" in cmd
    assert "-LiteralPath anvil-canary-abc123" in cmd
    assert "-Value abc123" in cmd
    assert "-NoNewline" in cmd
    assert "-Encoding ascii" in cmd
    assert "printf" not in cmd


def test_codex_marker_command_keeps_printf_on_posix():
    for system in ("Darwin", "Linux"):
        cmd = canary.marker_command("abc123", system=system)
        assert cmd == "printf %s abc123 > anvil-canary-abc123"
        assert "Set-Content" not in cmd


def test_codex_command_prompt_uses_powershell_on_windows(monkeypatch):
    monkeypatch.setattr(canary, "_host_system", lambda: "Windows")
    args = canary.CodexCanaryAdapter().command("/bin/codex", nonce="abc123")
    prompt = args[-1]
    assert "PowerShell command" in prompt
    assert canary.marker_command("abc123", system="Windows") in prompt
    assert "printf" not in prompt
    assert "anvil-canary-abc123" in prompt
    assert "shell tool" in prompt


def test_codex_command_prompt_keeps_printf_on_posix(monkeypatch):
    monkeypatch.setattr(canary, "_host_system", lambda: "Darwin")
    args = canary.CodexCanaryAdapter().command("/bin/codex", nonce="abc123")
    assert "printf %s abc123 > anvil-canary-abc123" in args[-1]
    assert "Set-Content" not in args[-1]


def test_codex_verify_accepts_powershell_command_event(tmp_path):
    adapter = canary.CodexCanaryAdapter()
    nonce = "abc123"
    (tmp_path / f"{canary.MARKER_PREFIX}{nonce}").write_text(
        nonce, encoding="utf-8")
    event = json.dumps({
        "type": "item.completed",
        "item": {
            "id": "item_0", "type": "command_execution",
            "command": canary.marker_command(nonce, system="Windows"),
            "exit_code": 0, "status": "completed",
        },
    })
    ok, detail = adapter.verify(tmp_path, nonce, event, 0)
    assert ok is True, detail


def test_codex_verify_distinguishes_failed_command_from_missing_tool(tmp_path):
    """#309：诊断要区分"工具未调用"和"命令执行失败"。"""
    adapter = canary.CodexCanaryAdapter()
    nonce = "abc123"

    # 没有任何 command_execution 事件：shell 工具没被调用。
    ok, detail = adapter.verify(tmp_path, nonce, "", 0)
    assert ok is False
    assert "did not run" in detail

    # 有 canary 命令事件但非零退出：命令执行失败，而不是工具未调用。
    failed_event = json.dumps({
        "type": "item.completed",
        "item": {
            "id": "item_0", "type": "command_execution",
            "command": canary.marker_command(nonce, system="Windows"),
            "exit_code": 1, "status": "completed",
        },
    })
    ok, detail = adapter.verify(tmp_path, nonce, failed_event, 0)
    assert ok is False
    assert "ran the canary command but it failed" in detail
    assert "did not run" not in detail


def test_codex_verify_requires_marker_and_command_event(tmp_path):
    adapter = canary.CodexCanaryAdapter()
    nonce = "abc123"
    marker = tmp_path / f"{canary.MARKER_PREFIX}{nonce}"
    marker.write_text(nonce, encoding="utf-8")
    event = json.dumps({
        "type": "item.completed",
        "item": {
            "id": "item_0", "type": "command_execution",
            "command": f"printf %s {nonce} > {canary.MARKER_PREFIX}{nonce}",
            "exit_code": 0, "status": "completed",
        },
    })
    ok, detail = adapter.verify(tmp_path, nonce, event, 0)
    assert ok is True, detail

    # 只有标记文件：可能是 apply_patch 等非 shell 工具创建的。
    ok, detail = adapter.verify(tmp_path, nonce, "", 0)
    assert ok is False
    assert "command_execution" in detail

    # 只有事件、没有标记文件。
    marker.unlink()
    ok, _ = adapter.verify(tmp_path, nonce, event, 0)
    assert ok is False

    # 事件成功但与 canary 标记无关。
    marker.write_text(nonce, encoding="utf-8")
    unrelated = json.dumps({
        "type": "item.completed",
        "item": {"type": "command_execution", "command": "echo hi",
                 "exit_code": 0, "status": "completed"},
    })
    ok, _ = adapter.verify(tmp_path, nonce, unrelated, 0)
    assert ok is False


def test_canary_timeout_comes_from_runtime_definition(conn, monkeypatch):
    captured = {}

    monkeypatch.setattr(canary, "runtime_info", lambda _conn, rid: {
        "runtime_id": rid, "display_name": rid, "executable": "/bin/echo",
        "detected_version": "1.0.0",
        "definition": {"canary": {"timeout_seconds": 180}},
        "status": "ready",
    })

    def fake_execute(_conn, *, timeout, **_kw):
        captured["timeout"] = timeout
        return {"ok": True, "detail": "ok", "output_tail": "", "duration_ms": 1}

    monkeypatch.setattr(canary, "_execute", fake_execute)
    result = canary.run_canary(
        conn, "codex-cli", adapter=FakeAdapter(), backend=FakeBackend())
    assert result["ok"] is True
    assert captured["timeout"] == 180.0


def test_pre_upgrade_canary_row_without_env_contract_is_not_reused(conn):
    """升级前遗留的缓存行（无 env_contract）即使 digest 匹配也不算当前证据。"""
    frozen = canary.resolve_for_run({}, None)
    conn.execute(
        "INSERT INTO runtime_canaries (id, runtime_id, cli_version, policy_digest, "
        "os, sandbox_backend, ok, skipped, detail, checked_at) "
        "VALUES ('legacy','claude-code','1.0.0',?,?,?,1,0,'old','2020-01-01')",
        (frozen.policy_digest, canary.os_tag(), "fake-sbx"))
    conn.commit()

    adapter = FakeAdapter()
    result = _run(conn, adapter, FakeBackend(), policy=frozen)
    assert result["cached"] is False, "旧库遗留行不得作为升级后的 canary 证据"
    assert adapter.verifications == 1
    row = conn.execute(
        "SELECT env_contract FROM runtime_canaries WHERE id='legacy'").fetchone()
    assert row["env_contract"] == canary.ENV_CONTRACT_VERSION


def test_capability_matrix_ignores_evidence_from_other_env_contract(conn, monkeypatch):
    """能力矩阵展示时同样按当前环境契约版本做 key 匹配。"""
    backend = FakeBackend()
    monkeypatch.setattr(sandbox_service, "get_backend", lambda: backend)
    _run(conn, FakeAdapter(), backend)

    def _entry():
        matrix = sandbox_service.capability_matrix(conn)
        return next(r for r in matrix["runtimes"]
                    if r["runtime_id"] == "claude-code")

    assert _entry()["key_matches"] is True
    assert _entry()["available"] is True

    monkeypatch.setattr(canary, "ENV_CONTRACT_VERSION", "next-contract-rev",
                        raising=False)
    stale = _entry()
    assert stale["key_matches"] is False
    assert stale["available"] is False


def _fake_version_output(monkeypatch, text: str) -> None:
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    monkeypatch.setattr(canary.subprocess, "run", fake_run)


def test_probe_cli_version_keeps_prerelease_from_nested_probe(monkeypatch):
    """#310：旧定义把 version_probe 放在 discovery 下，且正则要保留 alpha 段。"""
    _fake_version_output(monkeypatch, "codex-cli 0.174.0-alpha.17\n")
    definition = {
        "discovery": {
            "version_probe": {
                "args": ["--version"],
                "parse": r"regex:(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)",
            },
        },
    }
    assert canary._probe_cli_version(
        "/bin/codex", definition) == "0.174.0-alpha.17"


def test_probe_cli_version_default_regex_keeps_prerelease(monkeypatch):
    _fake_version_output(monkeypatch, "codex-cli 0.174.0-alpha.17\n")
    definition = {"version_probe": {"args": ["--version"]}}
    assert canary._probe_cli_version(
        "/bin/codex", definition) == "0.174.0-alpha.17"


def test_probe_cli_version_fallback_extracts_full_version(monkeypatch):
    """探针正则未命中时回退到完整版本提取，而不是截断。"""
    _fake_version_output(monkeypatch, "codex-cli 0.174.0-alpha.17\n")
    definition = {"version_probe": {"args": ["--version"], "parse": r"regex:^NOPE$"}}
    assert canary._probe_cli_version(
        "/bin/codex", definition) == "0.174.0-alpha.17"


def test_probe_cli_version_caches_repeated_probes(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="codex-cli 9.8.7\n", stderr="")

    monkeypatch.setattr(canary.subprocess, "run", fake_run)
    canary.clear_version_probe_cache()
    definition = {"version_probe": {"args": ["--version"]}}
    assert canary._probe_cli_version("/bin/codex", definition) == "9.8.7"
    assert canary._probe_cli_version("/bin/codex", definition) == "9.8.7"
    assert len(calls) == 1
    canary.clear_version_probe_cache()
    assert canary._probe_cli_version("/bin/codex", definition) == "9.8.7"
    assert len(calls) == 2
