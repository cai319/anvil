"""沙箱 HOME/TMP 环境重定向（M1）。"""
from __future__ import annotations

from pathlib import Path

from anvil.sandbox import env


def test_prepare_home_under_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    home, tmp = env.prepare_home(str(ws), str(tmp_path / "role"),
                                 str(tmp_path / "inst"))
    assert home == ws / ".anvil" / "home"
    assert home.is_dir()
    assert (home / ".claude").is_dir()
    assert tmp == tmp_path / "inst" / "tmp"
    assert tmp.is_dir()


def test_prepare_home_falls_back_to_role_home(tmp_path):
    role = tmp_path / "role"
    role.mkdir()
    home, tmp = env.prepare_home(None, str(role), str(tmp_path / "inst"))
    assert home == role / ".anvil" / "home"
    assert tmp.is_dir()


def test_apply_standard_env_redirects_cache_and_keeps_anvil(tmp_path):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    out = env.apply_standard_env(
        {"ANVIL_TOKEN": "role-token", "PATH": "/usr/bin"}, home=home, tmp=tmp)
    assert out["HOME"] == str(home)
    assert out["USERPROFILE"] == str(home)
    assert out["CLAUDE_CONFIG_DIR"] == str(home / ".claude")
    assert out["CLAUDE_CODE_TMPDIR"] == str(tmp)
    assert out["XDG_RUNTIME_DIR"] == str(home / ".cache")
    assert out["TMPDIR"] == str(tmp)
    assert out["TMP"] == str(tmp)
    assert out["TEMP"] == str(tmp)
    assert out["XDG_CACHE_HOME"] == str(home / ".cache")
    assert out["npm_config_cache"] == str(home / ".npm")
    assert out["PIP_CACHE_DIR"] == str(home / ".pip")
    assert out["ANVIL_TOKEN"] == "role-token"
    assert out["PATH"] == "/usr/bin"


def test_apply_standard_env_strips_host_session_markers(tmp_path):
    """从 agent shell 启动后端时，宿主会话变量不能带进角色进程。"""
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    out = env.apply_standard_env({
        "CLAUDECODE": "1",
        "CLAUDE_CODE_CHILD_SESSION": "1",
        "CLAUDE_CODE_CHILD_NOTES_DIR": "/private/tmp/claude-501/x",
        "CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/cc-socks/1.sock",
        "CLAUDE_CODE_MESSAGING_TOKEN": "secret",
        "CLAUDE_CODE_SESSION_ID": "uuid",
        "CLAUDE_CODE_EXECPATH": "/opt/homebrew/bin/claude",
        "CLAUDE_PID": "123",
        "XDG_RUNTIME_DIR": "/run/user/501",
        "TMPDIR": "/var/folders/x",
        "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-flash",
        "CLAUDE_CODE_EFFORT_LEVEL": "high",
        "ANTHROPIC_AUTH_TOKEN": "token",
        "PATH": "/usr/bin",
    }, home=home, tmp=tmp)
    for key in (
            "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION",
            "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_CODE_MESSAGING_SOCKET",
            "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_CODE_EXECPATH", "CLAUDE_PID"):
        assert key not in out
    assert out["CLAUDE_CODE_TMPDIR"] == str(tmp)
    assert out["XDG_RUNTIME_DIR"] == str(home / ".cache")
    assert out["TMPDIR"] == str(tmp)
    # Anvil 注入的模型/强度变量与模型凭证继续继承。
    assert out["CLAUDE_CODE_SUBAGENT_MODEL"] == "deepseek-flash"
    assert out["CLAUDE_CODE_EFFORT_LEVEL"] == "high"
    assert out["ANTHROPIC_AUTH_TOKEN"] == "token"
    assert out["PATH"] == "/usr/bin"


def test_host_session_env_reports_markers():
    assert env.host_session_env({
        "CLAUDECODE": "1", "PATH": "/usr/bin",
    }) == ["CLAUDECODE"]
    assert env.host_session_env({"PATH": "/usr/bin"}) == []


def test_host_claude_oauth_token_reads_windows_credentials(tmp_path):
    profile = tmp_path / "profile"
    cfg = profile / ".claude"
    cfg.mkdir(parents=True)
    (cfg / ".credentials.json").write_text(
        '{"claudeAiOauth":{"accessToken":"host-oauth-token"}}', encoding="utf-8")
    assert env.host_claude_oauth_token(
        {"USERPROFILE": str(profile)}, windows=True) == "host-oauth-token"
    # CLAUDE_CONFIG_DIR 优先于 USERPROFILE。
    custom = tmp_path / "custom-claude"
    custom.mkdir()
    (custom / ".credentials.json").write_text(
        '{"claudeAiOauth":{"accessToken":"custom-token"}}', encoding="utf-8")
    assert env.host_claude_oauth_token(
        {"USERPROFILE": str(profile), "CLAUDE_CONFIG_DIR": str(custom)},
        windows=True) == "custom-token"
    assert env.host_claude_oauth_token(
        {"USERPROFILE": str(tmp_path / "missing")}, windows=True) is None
    assert env.host_claude_oauth_token(
        {"USERPROFILE": str(profile)}, windows=False) is None


def test_host_claude_settings_env_reads_proxy_config(tmp_path):
    profile = tmp_path / "profile"
    cfg = profile / ".claude"
    cfg.mkdir(parents=True)
    (cfg / "settings.json").write_text(
        '{"env":{"ANTHROPIC_BASE_URL":"http://127.0.0.1:8787",'
        '"ANTHROPIC_AUTH_TOKEN":"proxy-token",'
        '"ANTHROPIC_MODEL":"claude-sonnet-4-6",'
        '"API_TIMEOUT_MS":120000,"FOO":"bar"}}', encoding="utf-8")
    (cfg / "settings.local.json").write_text(
        '{"env":{"ANTHROPIC_MODEL":"claude-opus-4-6"}}', encoding="utf-8")
    got = env.host_claude_settings_env(
        {"USERPROFILE": str(profile)}, windows=True)
    assert got == {
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:8787",
        "ANTHROPIC_AUTH_TOKEN": "proxy-token",
        "ANTHROPIC_MODEL": "claude-opus-4-6",
        "API_TIMEOUT_MS": "120000",
    }
    assert env.host_claude_settings_env(
        {"USERPROFILE": str(profile)}, windows=False) == {}


def test_host_claude_settings_env_tolerates_bom_and_oauth_key(tmp_path):
    profile = tmp_path / "profile"
    cfg = profile / ".claude"
    cfg.mkdir(parents=True)
    payload = (
        '{"env":{"ANTHROPIC_BASE_URL":"http://127.0.0.1:8787",'
        '"CLAUDE_CODE_OAUTH_TOKEN":"settings-token"}}'
    ).encode("utf-8")
    (cfg / "settings.json").write_bytes(b"\xef\xbb\xbf" + payload)
    assert env.host_claude_settings_env(
        {"USERPROFILE": str(profile)}, windows=True) == {
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:8787",
        "CLAUDE_CODE_OAUTH_TOKEN": "settings-token",
    }


def test_apply_standard_env_injects_host_claude_settings(tmp_path, monkeypatch):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    monkeypatch.setattr(env, "host_claude_settings_env", lambda _env: {
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:8787",
        "ANTHROPIC_AUTH_TOKEN": "proxy-token",
    })
    monkeypatch.setattr(env, "host_claude_oauth_token", lambda _env: "oauth-token")
    out = env.apply_standard_env(
        {"USERPROFILE": "/host/profile"}, home=home, tmp=tmp,
        inject_claude_auth=True)
    assert out["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8787"
    assert out["ANTHROPIC_AUTH_TOKEN"] == "proxy-token"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in out
    # 进程环境显式值优先于 settings.json。
    out = env.apply_standard_env(
        {"ANTHROPIC_BASE_URL": "http://explicit"}, home=home, tmp=tmp,
        inject_claude_auth=True)
    assert out["ANTHROPIC_BASE_URL"] == "http://explicit"
    assert out["ANTHROPIC_AUTH_TOKEN"] == "proxy-token"


def test_apply_standard_env_strips_codex_host_markers(tmp_path, monkeypatch):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    monkeypatch.setattr(env.config, "SANDBOX_STRIP_ENV", frozenset({"HOST_CUSTOM"}))
    out = env.apply_standard_env({
        "CODEX_SESSION_ID": "host-session",
        "CODEX_THREAD_ID": "host-thread",
        "CODEX_TOOL_CALL_ID": "host-call",
        "CODEX_CI": "1",
        "CODEX_PERMISSION_PROFILE": "host-profile",
        "CODEX_SANDBOX_FUTURE": "1",
        "CODEX_HOME": str(tmp_path / "codex-home"),
        "CODEX_API_KEY": "key",
        "CODEX_ACCESS_TOKEN": "token",
        "HOST_CUSTOM": "x",
        "PATH": "/usr/bin",
    }, home=home, tmp=tmp)
    for key in ("CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID",
                "CODEX_CI", "CODEX_PERMISSION_PROFILE", "CODEX_SANDBOX_FUTURE",
                "HOST_CUSTOM"):
        assert key not in out
    assert out["CODEX_HOME"] == str(tmp_path / "codex-home")
    assert out["CODEX_API_KEY"] == "key"
    assert out["CODEX_ACCESS_TOKEN"] == "token"


def test_apply_standard_env_bridges_existing_codex_home(tmp_path):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    profile = tmp_path / "profile"
    codex = profile / ".codex"
    codex.mkdir(parents=True)
    out = env.apply_standard_env(
        {"USERPROFILE": str(profile), "PATH": "/usr/bin"},
        home=home, tmp=tmp, runtime_id="codex-cli")
    assert out["CODEX_HOME"] == str(codex)


def test_apply_standard_env_explicit_codex_home_wins(tmp_path):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    custom = tmp_path / "custom-codex"
    custom.mkdir()
    out = env.apply_standard_env(
        {"CODEX_HOME": str(custom), "USERPROFILE": str(tmp_path / "profile")},
        home=home, tmp=tmp, runtime_id="codex-cli")
    assert out["CODEX_HOME"] == str(custom)


def test_apply_standard_env_drops_missing_codex_home(tmp_path):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    missing = tmp_path / "missing-codex"
    out = env.apply_standard_env(
        {"CODEX_HOME": str(missing), "USERPROFILE": str(tmp_path / "profile")},
        home=home, tmp=tmp, runtime_id="codex-cli")
    assert "CODEX_HOME" not in out


def test_apply_standard_env_does_not_bridge_codex_home_for_other_runtimes(tmp_path):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    profile = tmp_path / "profile"
    (profile / ".codex").mkdir(parents=True)
    out = env.apply_standard_env(
        {"USERPROFILE": str(profile)}, home=home, tmp=tmp, runtime_id="claude-code")
    assert "CODEX_HOME" not in out


def test_apply_standard_env_injects_host_claude_token(tmp_path, monkeypatch):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    monkeypatch.setattr(env, "host_claude_oauth_token", lambda _env: "host-token")
    out = env.apply_standard_env(
        {"USERPROFILE": "/host/profile", "PATH": "/usr/bin"},
        home=home, tmp=tmp, inject_claude_auth=True)
    assert out["CLAUDE_CODE_OAUTH_TOKEN"] == "host-token"
    # 显式模型凭证优先，不能被宿主文件覆盖。
    out = env.apply_standard_env(
        {"ANTHROPIC_API_KEY": "api-key"}, home=home, tmp=tmp,
        inject_claude_auth=True)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in out
    # 非 Claude 运行时默认不注入。
    out = env.apply_standard_env(
        {"USERPROFILE": "/host/profile"}, home=home, tmp=tmp)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in out


def test_mcp_probe_preserves_host_npm_cache(tmp_path):
    """MCP 握手探针必须沿用宿主 npm 缓存，否则 npx 会在空目录里重新下载。"""
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    host_cache = tmp_path / "host-npm"
    home.mkdir(); tmp.mkdir(); host_cache.mkdir()
    out = env.apply_standard_env(
        {"HOME": str(tmp_path / "host-home"),
         "npm_config_cache": str(host_cache)},
        home=home, tmp=tmp, preserve_host_npm_cache=True)
    assert out["HOME"] == str(home)
    assert out["npm_config_cache"] == str(host_cache)


def test_mcp_probe_falls_back_to_host_default_npm_cache(tmp_path):
    home = tmp_path / "home"
    tmp = tmp_path / "tmp"
    host_home = tmp_path / "host-home"
    home.mkdir(); tmp.mkdir(); host_home.mkdir()
    out = env.apply_standard_env(
        {"USERPROFILE": str(host_home)},
        home=home, tmp=tmp, preserve_host_npm_cache=True)
    assert out["npm_config_cache"] == str(host_home / ".npm")
