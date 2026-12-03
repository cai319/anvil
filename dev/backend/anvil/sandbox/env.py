"""沙箱内 HOME/TMP/缓存的重定向。

目标：agent 的会话、CLI 配置与缓存只落在任务工作区（``.anvil/home``）与实例
临时目录，不写宿主 ``~/.claude`` / ``~/.config``。模型凭证仍走继承的环境变量。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .. import config

# 宿主 Claude Code/agent 会话变量：描述的是宿主会话，不是 Anvil 角色运行时。
# 带进沙箱会指向写范围之外（例如 /private/tmp/claude-<uid>）或改变嵌套会话行为。
HOST_SESSION_ENV = frozenset({
    "CLAUDECODE",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_SSE_PORT",
    "CLAUDE_CODE_SHELL_PREFIX",
    "CLAUDE_PID",
    # 宿主 Codex 会话会把这些标记传给子进程；它们描述的是宿主会话，
    # 会让沙箱内的 Codex/shell 误以为是嵌套会话。认证变量在 CODEX_KEEP_ENV。
    "CODEX_CI",
    "CODEX_PERMISSION_PROFILE",
    "CODEX_SANDBOX",
    "CODEX_SANDBOX_NETWORK_DISABLED",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
    "CODEX_TOOL_CALL_ID",
    "XDG_RUNTIME_DIR",
})

# Codex 认证/配置入口：必须继承，不能随宿主会话标记一起剥掉。
CODEX_KEEP_ENV = frozenset({"CODEX_HOME", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"})


def host_session_keys(env: dict[str, str] | None = None) -> set[str]:
    """返回应从子 CLI 环境剥离的键：内置标记 + 配置追加 + CODEX_SANDBOX*。"""
    keys = set(HOST_SESSION_ENV) | set(config.SANDBOX_STRIP_ENV)
    for key in (env or {}):
        if str(key).startswith("CODEX_SANDBOX"):
            keys.add(str(key))
    keys.difference_update(CODEX_KEEP_ENV)
    return keys

# Anvil 自己注入、必须保留的 Claude Code 运行变量。
KEEP_CLAUDE_CODE = frozenset({
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "CLAUDE_CODE_EFFORT_LEVEL",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS",
    "CLAUDE_EFFORT",
})

HOST_PATH_PREFIXES = ("/Users/", "/private/", "/var/", "/tmp/")

# 已有这些环境变量时不再从宿主 Claude 配置提取 token，避免覆盖显式配置。
_CLAUDE_ENV_AUTH_KEYS = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
)

# settings.json 里只桥接 Claude/Anthropic 相关变量，避免把任意宿主 env 带进沙箱。
_CLAUDE_SETTINGS_EXTRA_KEYS = frozenset({
    "API_TIMEOUT_MS",
    "ENABLE_TOOL_SEARCH",
    "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS",
})


def _is_claude_settings_key(key: str) -> bool:
    return (key.startswith("ANTHROPIC_") or key in _CLAUDE_SETTINGS_EXTRA_KEYS
            or key in _CLAUDE_ENV_AUTH_KEYS)


def _host_claude_config_dir(env: dict[str, str]) -> Path | None:
    raw = str(env.get("CLAUDE_CONFIG_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    profile = str(env.get("USERPROFILE") or env.get("HOME") or "").strip()
    if not profile:
        return None
    return Path(profile).expanduser() / ".claude"


def host_claude_settings_env(env: dict[str, str], *,
                             windows: bool | None = None) -> dict[str, str]:
    """读取宿主 Claude Code settings.json 中代理/模型相关的 ``env``。

    本机常用 ``ANTHROPIC_BASE_URL=http://127.0.0.1:<port>`` +
    ``ANTHROPIC_AUTH_TOKEN`` 走本地代理；这些值通常只存在于宿主的
    ``.claude/settings.json``，HOME 被沙箱重定向后 Claude Code 读不到。
    只桥接 ANTHROPIC_* 与少量 Claude 运行变量，不复制整份 settings。
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return {}
    cfg = _host_claude_config_dir(env)
    if cfg is None:
        return {}
    merged: dict[str, str] = {}
    for name in ("settings.json", "settings.local.json"):
        try:
            # Windows 编辑器/PowerShell 可能写入 UTF-8 BOM；json.loads 不接受 BOM。
            payload = json.loads(
                (cfg / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, AttributeError):
            continue
        values = payload.get("env") if isinstance(payload, dict) else None
        if not isinstance(values, dict):
            continue
        for key, value in values.items():
            text_key = str(key or "").strip()
            if not _is_claude_settings_key(text_key) or value is None:
                continue
            text = str(value).strip()
            if text:
                merged[text_key] = text
    return merged


def host_claude_oauth_token(env: dict[str, str], *,
                            windows: bool | None = None) -> str | None:
    """读取宿主 Claude Code 的 OAuth access token（仅 Windows 文件式凭证）。

    Windows 上 Claude Code 把 OAuth 登录写在
    ``%USERPROFILE%\\.claude\\.credentials.json``（或 ``CLAUDE_CONFIG_DIR``）。
    沙箱把 HOME/CLAUDE_CONFIG_DIR 重定向后看不到该文件，导致 canary/角色报
    ``Not logged in``；这里只提取 token 注入 ``CLAUDE_CODE_OAUTH_TOKEN``，不复制
    整份配置。macOS 走 Keychain，不由该函数处理。
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return None
    cfg = _host_claude_config_dir(env)
    if cfg is None:
        return None
    try:
        payload = json.loads(
            (cfg / ".credentials.json").read_text(encoding="utf-8-sig"))
        token = ((payload or {}).get("claudeAiOauth") or {}).get("accessToken")
    except (OSError, ValueError, AttributeError):
        return None
    token = str(token or "").strip()
    return token or None


def host_session_env(env: dict[str, str]) -> list[str]:
    """返回环境里仍存在的宿主会话标记（doctor 用于检测从 agent shell 启动）。"""
    return sorted(key for key in HOST_SESSION_ENV if key in env)


def prepare_home(workspace: str | None, role_home: str | None,
                 instance_dir: str | None) -> tuple[Path, Path]:
    """创建并返回 (home, tmp)。home 在 cwd/workspace 的 .anvil/home 下。"""
    base = Path(workspace or role_home or config.DATA_DIR)
    home = base / config.SANDBOX_HOME_DIRNAME
    tmp = Path(instance_dir or (home / "tmp")) / "tmp"
    for path in (home, home / ".claude", home / ".cache",
                 home / ".config", home / ".local" / "share", tmp):
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return home, tmp


def host_codex_home(env: dict[str, str]) -> str | None:
    """宿主 Codex 配置目录；仅返回真实存在的目录，避免 Codex 硬报错。"""
    raw = str(env.get("CODEX_HOME") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        return str(path) if path.is_dir() else None
    profile = str(env.get("USERPROFILE") or env.get("HOME") or "").strip()
    if not profile:
        return None
    path = Path(profile).expanduser() / ".codex"
    return str(path) if path.is_dir() else None


def apply_standard_env(env: dict[str, str], *, home: Path, tmp: Path,
                       inject_claude_auth: bool = False,
                       runtime_id: str | None = None,
                       preserve_host_npm_cache: bool = False) -> dict[str, str]:
    """在已清洗的环境上覆盖 HOME/TMP/缓存；ANVIL_* 运行变量保持不变。

    ``preserve_host_npm_cache`` 用于 MCP 握手探针：探针只运行一条
    ``npx <package>`` 命令，若把 npm 缓存重定向到每次新建的空目录，npx 会在
    8 秒握手窗口内重新联网下载整个包，受限网络下必然超时。保留宿主缓存
    路径，让 npx 直接命中宿主已缓存的包。
    """
    out = dict(env)
    host_npm_cache = str(out.get("npm_config_cache") or "").strip()
    host_home = str(out.get("USERPROFILE") or out.get("HOME") or "").strip()
    if not host_npm_cache and host_home:
        host_npm_cache = str(Path(host_home) / ".npm")
    # 先剥掉宿主会话标记；再兜底剥掉仍指向宿主路径的 CLAUDE_CODE_*（模型凭证除外）。
    for key in host_session_keys(out):
        out.pop(key, None)
    for key in list(out):
        if (key.startswith("CLAUDE_CODE_") and key not in KEEP_CLAUDE_CODE
                and isinstance(out.get(key), str)
                and str(out[key]).startswith(HOST_PATH_PREFIXES)):
            out.pop(key, None)
    home_s = str(home)
    tmp_s = str(tmp)
    out.update({
        "HOME": home_s,
        "USERPROFILE": home_s,
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        # Claude Code 原生 CLI 的项目临时目录默认固定为 /private/tmp/claude-<uid>，
        # 不读 TMPDIR；这个变量是实测可用的覆盖方式（见 v1.62.1 兼容性矩阵）。
        "CLAUDE_CODE_TMPDIR": tmp_s,
        "XDG_RUNTIME_DIR": str(home / ".cache"),
        "TMPDIR": tmp_s,
        "TMP": tmp_s,
        "TEMP": tmp_s,
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "PIP_CACHE_DIR": str(home / ".pip"),
        "GOCACHE": str(home / ".cache" / "go-build"),
        "CARGO_HOME": str(home / ".cargo"),
    })
    if preserve_host_npm_cache and host_npm_cache:
        out["npm_config_cache"] = host_npm_cache
        userconfig = str(out.get("npm_config_userconfig") or "").strip()
        if not userconfig and host_home:
            candidate = Path(host_home) / ".npmrc"
            if candidate.is_file():
                userconfig = str(candidate)
        if userconfig:
            out["npm_config_userconfig"] = userconfig
    else:
        out["npm_config_cache"] = str(home / ".npm")
    drive, tail = os.path.splitdrive(home_s)
    if drive:
        out["HOMEDRIVE"] = drive
        out["HOMEPATH"] = tail
    if runtime_id == "codex-cli":
        # HOME 已重定向；备份/桥接宿主真实配置目录，但不复制 auth.json。
        codex_home = host_codex_home(env)
        if codex_home:
            out["CODEX_HOME"] = codex_home
        else:
            # 指向不存在的目录会让 Codex 直接报错；让默认解析落到沙箱 HOME。
            out.pop("CODEX_HOME", None)
    if inject_claude_auth:
        # 宿主 settings.json 的代理/模型 env 优先于 OAuth 文件；进程环境已显式
        # 设置的 key 仍最高优先，不被 settings 覆盖。
        for key, value in host_claude_settings_env(env).items():
            if not str(out.get(key) or "").strip():
                out[key] = value
        if not any(
                str(out.get(key) or "").strip() for key in _CLAUDE_ENV_AUTH_KEYS):
            token = host_claude_oauth_token(env)
            if token:
                out["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return out
