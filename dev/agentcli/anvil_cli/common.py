"""Anvil CLI shared runtime: Typer app, HTTP transport and output helpers.

Exit codes (design §7.3): 0 ok · 1 generic · 2 usage · 3 conflict · 4 forbidden.
"""
from __future__ import annotations

import codecs
import json
import locale
import os
import ipaddress
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import typer

try:
    from . import __version__
except ImportError:  # pragma: no cover - 支持直接执行 main.py 的开发场景
    __version__ = "unknown"

try:  # Typer 0.27+ 内置 click；旧版本仍用外部 click
    from typer._click.core import Exit as ClickExit
    from typer._click.exceptions import UsageError as ClickUsageError
except ImportError:  # pragma: no cover - 兼容 typer<0.27
    from click.exceptions import Exit as ClickExit
    from click.exceptions import UsageError as ClickUsageError

from .epilogs import MAIN_EPILOG

_CJK_CODECS = {
    "gbk", "gb2312", "gb18030", "hz",
    "big5", "cp950", "cp932", "shift_jis",
    "cp949", "euc_kr", "johab",
}


def _force_utf8_stdio() -> None:
    if os.name != "nt" or "pytest" in sys.modules:
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            if (stream is not None and hasattr(stream, "reconfigure")
                    and not stream.isatty()):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def _try_decode(raw: bytes, encoding: str) -> str | None:
    try:
        return raw.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return None


def _is_cjk_char(ch: str) -> bool:
    return (
        "㐀" <= ch <= "䶿"      # CJK 扩展 A
        or "一" <= ch <= "鿿"   # CJK 基本区
        or "　" <= ch <= "〿"   # CJK 标点
        or "＀" <= ch <= "￯"   # 全角字符
        or "぀" <= ch <= "ヿ"   # 日文假名
        or "가" <= ch <= "힯"   # 谚文
        or "𠀀" <= ch <= "𿿿"   # CJK 扩展 B+
    )


def _cjk_stats(text: str) -> tuple[int, int]:
    """返回 (CJK 字符数, 最长连续 CJK 串长度)。"""
    count = 0
    run = 0
    best = 0
    for ch in text:
        if _is_cjk_char(ch):
            count += 1
            run += 1
            best = max(best, run)
        else:
            run = 0
    return count, best


def _fallback_encoding() -> str:
    """系统 ANSI 代码页（规范化 codec 名，忽略 UTF-8 mode）。"""
    try:
        getter = getattr(locale, "getencoding", None)
        encoding = getter() if getter is not None else locale.getpreferredencoding(False)
    except Exception:  # noqa: BLE001
        return "utf-8"
    try:
        return codecs.lookup(encoding or "utf-8").name
    except LookupError:
        return encoding or "utf-8"


def _decode_file_bytes(data: bytes) -> str:
    """文件解码：UTF-8/UTF-16/UTF-32（含 BOM）、无 BOM UTF-16、GBK。"""
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig", errors="replace")
    if data.startswith(codecs.BOM_UTF32_LE) or data.startswith(codecs.BOM_UTF32_BE):
        return data.decode("utf-32", errors="replace")
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        return data.decode("utf-16", errors="replace")
    if len(data) >= 4 and data.count(0) > len(data) // 4:
        even_nuls = data[0::2].count(0)
        odd_nuls = data[1::2].count(0)
        if odd_nuls > even_nuls * 4:
            return data.decode("utf-16-le", errors="replace")
        if even_nuls > odd_nuls * 4:
            return data.decode("utf-16-be", errors="replace")
    text = _try_decode(data, "utf-8")
    if text is not None:
        return text
    pref = _fallback_encoding()
    if pref in _CJK_CODECS:
        text = _try_decode(data, pref)
        if text is not None:
            return text
    high = sum(1 for byte in data if byte >= 0x80)
    if high >= 4:
        text = _try_decode(data, "gb18030")
        if text is not None:
            cjk, run = _cjk_stats(text)
            if cjk >= 2 and run >= 2 and high == 2 * cjk:
                return text
    for enc in (pref, "gb18030", "cp1252"):
        text = _try_decode(data, enc)
        if text is not None:
            return text
    return data.decode("utf-8", errors="replace")


def _read_text_file(path: str) -> str:
    """读文本文件（兼容 UTF-8/UTF-16/GBK）；不可读时抛 OSError。

    与 Path.read_text 一致：\r\n / \r 归一为 \n，避免 Windows 读改写出现 \r\r\n。
    """
    with open(path, "rb") as fh:
        text = _decode_file_bytes(fh.read())
    return text.replace("\r\n", "\n").replace("\r", "\n")

_force_utf8_stdio()

HELP_CTX = {"help_option_names": ["-h", "--help"], "max_content_width": 100}

class GuidedTyper(typer.Typer):
    """Typer 参数错误统一追加 --help 提示，减少 Agent 凭直觉猜命令。"""

    def __call__(self, *args, **kwargs):
        kwargs.setdefault("standalone_mode", False)
        try:
            return super().__call__(*args, **kwargs)
        except ClickUsageError as exc:
            exc.show()
            typer.echo("hint: 运行 `anvil <command> -h` 查看完整用法与示例。",
                       err=True)
            raise SystemExit(exc.exit_code)
        except ClickExit as exc:
            raise SystemExit(exc.exit_code)

app = GuidedTyper(help="Anvil 本地多 Agent 编排服务 CLI", no_args_is_help=True,
                  context_settings=HELP_CTX, epilog=MAIN_EPILOG)

def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"anvil {__version__}")
        raise typer.Exit()

@app.callback()
def _root(
    version: bool = typer.Option(
        False, "--version", callback=_show_version, is_eager=True,
        help="显示 CLI 版本并退出"),
) -> None:
    """Anvil 本地多 Agent 编排服务 CLI。"""

def _usage_error(message: str, hint: str | None = None) -> None:
    """统一的参数错误：一行原因 + 一行可执行提示，退出码 2。"""
    typer.echo(f"error: {message}", err=True)
    if hint:
        typer.echo(f"hint: {hint}", err=True)
    raise typer.Exit(2)


ENDPOINT = os.environ.get("ANVIL_ENDPOINT", "http://127.0.0.1:7317")

def _read_token_file() -> str:
    """人类 CLI 的可选 token 文件；Agent 由 ANVIL_TOKEN 注入运行级 token。"""
    candidates = []
    if os.environ.get("ANVIL_TOKEN_FILE"):
        candidates.append(Path(os.environ["ANVIL_TOKEN_FILE"]))
    if os.environ.get("ANVIL_DATA_DIR"):
        candidates.append(Path(os.environ["ANVIL_DATA_DIR"]) / "auth-token")
    # 源码/打包安装的项目根 data/auth-token（与后端默认 DATA_DIR 一致）。
    candidates.append(
        Path(__file__).resolve().parents[2].parent / "data" / "auth-token")
    candidates.append(Path.cwd() / "data" / "auth-token")
    candidates.append(Path.home() / ".config" / "Anvil" / "token")
    for candidate in candidates:
        try:
            value = candidate.expanduser().read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return ""

TOKEN = os.environ.get("ANVIL_TOKEN", "").strip() or _read_token_file()
AGENT_SLUG = os.environ.get("ANVIL_AGENT_SLUG", "")
DEFAULT_TASK = os.environ.get("ANVIL_TASK_ID", "")

def _is_loopback_endpoint(endpoint: str) -> bool:
    """Whether ``endpoint`` points at this machine.

    Agent CLI calls talk to a local Anvil backend. On hosts with a system or
    environment HTTP proxy (for example Clash on macOS), httpx's ``trust_env``
    routes ``127.0.0.1``/``localhost`` through the proxy, which returns an
    opaque 502 before the request reaches Anvil. Local endpoints must never be
    proxied; remote endpoints still honor the host's proxy settings.
    """
    try:
        host = (urlsplit(str(endpoint or "")).hostname or "").strip().lower()
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=ENDPOINT, timeout=30.0,
        trust_env=not _is_loopback_endpoint(ENDPOINT))


def _headers() -> dict[str, str]:
    h = {}
    if TOKEN:
        h["X-Anvil-Session"] = TOKEN
    if AGENT_SLUG:
        h["X-Anvil-Role"] = AGENT_SLUG
    else:
        # 人类 CLI：共享 token 只代表 human，不能冒充 agent。
        h["X-Anvil-Role"] = "human"
    return h


def _exit_for(status: int) -> int:
    if 200 <= status < 300:
        return 0
    if status in (400, 422):
        return 2
    if status in (401, 403):
        return 4
    if status == 409:
        return 3
    return 1


def _server_hint(status: int) -> str | None:
    if status in (400, 422):
        return "参数不合法；运行 `anvil <command> --help` 查看用法与示例。"
    if status == 401:
        return ("平台故障：Anvil 会话缺失或过期（不是任务失败）。不要直写 "
                "data/anvil.db 或修改 sessions；请唤醒 human 续期/重启后端。")
    if status == 403:
        return "权限不足；人类操作需 human token，角色操作需对应 run token。"
    if status == 404:
        return "目标不存在或不属于当前任务；检查 id 是否正确。"
    if status == 409:
        return "状态冲突；先用 task show / step show 确认当前状态，不要盲目重试。"
    if status >= 500:
        return "后端内部错误；查看 anvil 服务端日志。"
    return None


def _call(method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
    if not TOKEN:
        typer.echo("error: 未配置 Anvil token", err=True)
        typer.echo(
            "hint: Agent 使用后端注入的 ANVIL_TOKEN；人类可设置 ANVIL_TOKEN 或把 token "
            "写入 ~/.config/Anvil/token（数据目录 auth-token）。", err=True)
        raise typer.Exit(2)
    try:
        with _client() as c:
            r = c.request(method, path, json=body, params=params, headers=_headers())
    except httpx.HTTPError as exc:
        typer.echo(f"error: 无法连接后端: {exc}", err=True)
        typer.echo("hint: 确认后端已启动（cd dev/backend && python run_server.py），"
                   "或设置 ANVIL_ENDPOINT。", err=True)
        raise typer.Exit(1)
    if r.status_code >= 300:
        detail = r.text
        try:
            payload = r.json()
            if isinstance(payload, dict):
                detail = payload.get("detail") or payload.get("message") or r.text
        except ValueError:
            pass
        if isinstance(detail, (dict, list)):
            detail = json.dumps(detail, ensure_ascii=False)
        if not str(detail).strip():
            detail = f"HTTP {r.status_code}"
        typer.echo(f"error: {detail}", err=True)
        hint = _server_hint(r.status_code)
        if hint:
            typer.echo(f"hint: {hint}", err=True)
        raise typer.Exit(_exit_for(r.status_code))
    if not r.content:
        return None
    return r.json()


def _emit(data: Any, as_json: bool) -> None:
    if as_json or data is None or isinstance(data, (dict, list)):
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        typer.echo(data)

def _fields_json(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        _usage_error(f"--fields 不是合法 JSON: {exc}",
                     "传 JSON 对象，例如 --fields '{\"rule\":\"...\"}'。")
    if not isinstance(value, dict):
        _usage_error("--fields 必须是 JSON 对象",
                     "不要传数组或字符串；例如 --fields '{\"rule\":\"...\"}'。")
    return value

def _call_via_entry(method: str, path: str, body: Any = None,
                    params: dict | None = None) -> Any:
    """调用 ``anvil_cli.main._call``，保留测试的单一 monkeypatch 接缝。

    HTTP 传输层在 common；命令模块通过本函数在调用时解析入口模块的 ``_call``，
    这样 ``monkeypatch.setattr(anvil_cli.main, "_call", ...)`` 仍对全部命令生效。
    """
    from . import main as _main

    return _main._call(method, path, body, params)
