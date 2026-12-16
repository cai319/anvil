"""Utility LLM 调用：复用 CLI 运行时的登录态，不直连模型 API。

用于「AI 生成画像/角色」等内务请求。运行时按以下优先级选择：
1. 调用方显式指定的 runtime_id（角色自身 / 创建者运行时）；
2. 运行时页设置的默认运行时（settings.default_runtime）；
3. ANVIL_DEFAULT_RUNTIME；
4. 第一个可用（优先 ready）的运行时。

这样用户不需要为后端单独配置 ANTHROPIC_*：Claude Code / Codex / Gemini 的
登录态与网关配置都由运行时自己管理。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from .. import config
from ..graph.render import render_template
from ..util import decode_text_file, force_utf8_stdio, scrub_agent_env
from . import governance, runtime as runtime_service

DEFAULT_RUNTIME_KEY = "default_runtime"

# 不泄漏给子进程的编排器会话变量（与 daemon / platform 层保持一致）。
_SESSION_ENV_PREFIXES = ("CLAUDE_CODE_",)
_SESSION_ENV_KEYS = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ATTENDED"}


class UtilityError(RuntimeError):
    """运行时不可用或 utility 调用失败。"""


def extract_json_object(text: str) -> dict | None:
    """从运行时输出中取第一个完整 JSON 对象（兼容前后夹杂说明文字）。"""
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text or ""):
        if ch != "{":
            continue
        try:
            data, _ = decoder.raw_decode(text[i:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def get_default_runtime_id(conn: sqlite3.Connection) -> str:
    """有效默认运行时：运行时页设置 → ANVIL_DEFAULT_RUNTIME → 空串。"""
    configured = str(governance.get_setting(conn, DEFAULT_RUNTIME_KEY) or "").strip()
    return configured or config.DEFAULT_RUNTIME


def set_default_runtime_id(conn: sqlite3.Connection, runtime_id: str) -> None:
    governance.set_setting(conn, DEFAULT_RUNTIME_KEY, runtime_id)


def _definition(runtime_id: str) -> dict:
    return runtime_service.load_definitions().get(runtime_id) or {}


def _clean_env(extra: dict[str, str]) -> dict[str, str]:
    base = {
        k: v for k, v in os.environ.items()
        if not k.startswith(_SESSION_ENV_PREFIXES) and k not in _SESSION_ENV_KEYS
    }
    merged = scrub_agent_env(base, allow_run_token=False)
    merged.update(scrub_agent_env(extra, allow_run_token=False))
    # 与 daemon/one-shot 一致：Windows 上强制 Python 子进程 UTF-8 stdio。
    return force_utf8_stdio(merged)


def _resolve_runtime(conn: sqlite3.Connection, preferred_id: str | None = None) -> tuple[dict, dict]:
    """返回 (runtimes 表行, YAML definition)。"""
    candidates: list[str] = []
    for rid in (preferred_id, get_default_runtime_id(conn)):
        rid = str(rid or "").strip()
        if rid and rid not in candidates:
            candidates.append(rid)

    problems: list[str] = []
    for rid in candidates:
        rt = runtime_service.get(conn, rid)
        if rt is None:
            problems.append(f"{rid}: 未注册")
            continue
        if not rt.get("enabled"):
            problems.append(f"{rid}: 已禁用")
            continue
        if not rt.get("executable_path"):
            problems.append(f"{rid}: 未找到可执行文件")
            continue
        return rt, _definition(rid)

    # 显式/默认都不可用时，退到第一个可用运行时：先 ready，再 unverified。
    runtimes = runtime_service.list_all(conn)
    for want in ("ready", "unverified"):
        for rt in runtimes:
            if (rt.get("enabled") and rt.get("executable_path")
                    and rt.get("status") == want):
                return rt, _definition(rt["id"])

    detail = ("；".join(problems) + "；") if problems else ""
    raise UtilityError(
        f"没有可用的运行时（{detail}请在「运行时」页扫描本地运行时，"
        "确认至少一个状态为 ready）"
    )


def resolve_runtime_id(conn: sqlite3.Connection, preferred_id: str | None = None) -> str:
    """返回本次 utility 调用实际会使用的运行时 ID。"""
    rt, _ = _resolve_runtime(conn, preferred_id)
    return rt["id"]


_PROMPT_PLACEHOLDER = re.compile(r"\{\{\s*prompt\s*\}\}")


def _format_budget(value: float) -> str:
    """5.0 -> "5"，2.5 -> "2.5"；避免把整美元预算写成浮点尾巴。"""
    return str(int(value)) if float(value).is_integer() else str(value)


def _inject_utility_args(args: list[str], templates: list[str],
                         extra: list[str]) -> list[str]:
    """把显式 model/预算参数插到 prompt 之前。

    claude-code 用独立的 ``--`` 分隔 prompt，gemini 用 ``--prompt`` 取值旗标；
    两者都应留在插入参数之后，否则参数会被当成 prompt 内容。
    """
    if not extra:
        return args
    idx = next(
        (i for i, tpl in enumerate(templates) if _PROMPT_PLACEHOLDER.search(str(tpl))),
        None,
    )
    if idx is None:
        return [*args, *extra]
    if idx > 0 and str(templates[idx - 1]).strip() in ("--", "--prompt"):
        idx -= 1
    return [*args[:idx], *extra, *args[idx:]]


def generate(conn: sqlite3.Connection, prompt: str, *, runtime_id: str | None = None,
             timeout: float | None = None, effort: str | None = None,
             model: str | None = None, max_budget_usd: float | None = None,
             close_conn: bool = False) -> str:
    """用 CLI 运行时执行一次一次性 prompt，返回其 stdout。

    ``effort`` / ``model`` / ``max_budget_usd`` 显式覆盖 config 默认值；
    ``model`` 为空时不传 ``--model``，``max_budget_usd <= 0`` 时不传
    ``--max-budget-usd``。
    """
    try:
        rt, definition = _resolve_runtime(conn, runtime_id)
    finally:
        if close_conn and conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    # Windows: 已注册的 .cmd/.bat 也尽量升级为原生 .exe，避免 cmd.exe 破坏中文参数。
    executable = runtime_service.effective_executable(rt["executable_path"]) or rt["executable_path"]
    invocation = definition.get("invocation") or {}
    args_tpl = invocation.get("args") or []
    if not args_tpl:
        raise UtilityError(f"运行时 {rt['id']} 未定义 invocation.args，无法执行生成")

    effort_value = str(
        effort if effort is not None else config.UTILITY_EFFORT or "low").strip() or "low"
    model_value = str(
        model if model is not None else config.UTILITY_MODEL or "").strip()
    budget_value = (config.UTILITY_MAX_BUDGET_USD
                    if max_budget_usd is None else max_budget_usd)
    try:
        budget_number = float(budget_value or 0)
    except (TypeError, ValueError) as exc:
        raise UtilityError(f"无效的 max_budget_usd: {budget_value!r}") from exc
    extra_args: list[str] = []
    if model_value:
        extra_args += ["--model", model_value]
    if budget_number > 0:
        extra_args += ["--max-budget-usd", _format_budget(budget_number)]

    timeout_s = float(timeout or config.UTILITY_TIMEOUT_SECONDS)
    with tempfile.TemporaryDirectory(prefix="anvil-utility-") as tmp:
        # The runtime args reference --mcp-config; keep an empty config so a
        # one-shot utility call never fails on a missing file.
        try:
            Path(tmp, ".mcp.json").write_text(
                '{"mcpServers": {}}', encoding="utf-8")
        except OSError:
            pass
        ctx = {
            "prompt": prompt,
            "workspace_path": tmp,
            "permission_mode": config.DEFAULT_PERMISSION_MODE,
            "effort": effort_value,
            "task_id": "",
            "agent_slug": "utility",
            "session_token": "",
        }
        args = [render_template(str(a), ctx) for a in args_tpl]
        args = _inject_utility_args(args, args_tpl, extra_args)
        env = {
            k: render_template(str(v), ctx)
            for k, v in (invocation.get("env") or {}).items()
        }
        # 运行时 YAML 可能把 endpoint 写死为 7317；utility 调用以当前服务为准。
        env["ANVIL_ENDPOINT"] = f"http://{config.HOST}:{config.PORT}"
        cwd = render_template(str(invocation.get("cwd") or tmp), ctx)
        if not os.path.isdir(cwd):
            cwd = tmp
        try:
            proc = subprocess.run(
                [executable, *args],
                cwd=cwd,
                env=_clean_env(env),
                capture_output=True,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise UtilityError(f"运行时 {rt['id']} 生成超时（{timeout_s:.0f}s）") from exc
        except Exception as exc:  # noqa: BLE001
            raise UtilityError(f"无法启动运行时 {rt['id']}: {exc}") from exc

    stdout = decode_text_file(proc.stdout or b"")
    stderr = decode_text_file(proc.stderr or b"")
    text = stdout.strip()
    if proc.returncode != 0:
        log = (stdout + stderr).strip()[:500]
        raise UtilityError(f"运行时 {rt['id']} 退出码 {proc.returncode}: {log or '无输出'}")
    if not text:
        raise UtilityError(f"运行时 {rt['id']} 没有返回内容")
    return text
