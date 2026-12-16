"""运行时环境金丝雀。

在目标沙箱后端里**真实启动**运行时 CLI，并让它通过 Bash 工具产生一个带 nonce 的
文件。只有文件的副作用的出现才算通过：模型只复述 ``CANARY_OK`` 不算数。这样能抓住
v1.62.1 那类“CLI 退出码 0、Bash 工具其实没执行”的静默降级。

缓存键固定为 ``(runtime, cli_version, policy_digest, os, sandbox_backend,
env_contract)``；任一变化都会重跑。``env_contract`` 取**运行时代码当前**的
环境契约版本（不是 run 冻结的 policy_digest 里的旧值），因此升级后恢复的 run
即使复用停机前冻结的 ``sandbox_policy``，也不会命中升级前的旧证据。结果为失败时
同样缓存，避免每次调度都消耗模型调用；修复环境后用
``anvil sandbox self-check --force`` 主动刷新。

适配器接缝：新增运行时实现 :class:`CanaryAdapter` 并注册到 ``_ADAPTERS`` 即可。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Protocol

from .. import config
from ..util import (decode_child_output, normalize_version, now_iso,
                    scrub_agent_env)
from . import env as sandbox_env
from .policy import ENV_CONTRACT_VERSION, resolve_for_run
from .ports import SandboxPolicy, SpawnRequest

CANARY_TIMEOUT_SECONDS = 120
MARKER_PREFIX = "anvil-canary-"
# 保留完整的预发布/构建段（0.174.0-alpha.17），避免金丝雀只存 0.174.0。
_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)")
_DEFAULT_VERSION_PARSE = f"regex:{_VERSION_RE.pattern}"


class CanaryAdapter(Protocol):
    """每种运行时的金丝雀命令与判定；保持无 DB、可替换以便测试。"""

    runtime_id: str

    def cli_version(self, executable: str, definition: dict) -> str | None:
        ...

    def command(self, executable: str, *, nonce: str,
                definition: dict | None = None) -> list[str]:
        ...

    def verify(self, probe_dir: Path, nonce: str, output: str,
               returncode: int | None) -> tuple[bool, str]:
        ...


# Process-local CLI version probe cache: run_canary probes the executable
# before every cache lookup; on slow process-spawn platforms that turned each
# dispatch-guard check in a scheduler tick into seconds of subprocess IO.
# Keyed by executable identity + probe args/parse with a short TTL so a CLI
# upgrade (file mtime/size change or TTL expiry) is still picked up.
_VERSION_PROBE_TTL_SECONDS = 60.0
_VERSION_PROBE_CACHE: dict[tuple, tuple[float, str | None]] = {}
_VERSION_PROBE_LOCK = threading.Lock()


def clear_version_probe_cache() -> None:
    with _VERSION_PROBE_LOCK:
        _VERSION_PROBE_CACHE.clear()


def _probe_cache_key(executable: str, args: list, parse: str) -> tuple:
    try:
        st = os.stat(executable)
        file_sig: tuple | None = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        file_sig = None
    return (executable, tuple(str(a) for a in args), parse, file_sig)


def _probe_cli_version(executable: str, definition: dict) -> str | None:
    """按运行时定义的 ``version_probe`` 探测版本；失败不影响金丝雀本身。

    顶层 ``version_probe`` 优先；旧定义放在 ``discovery`` 下时也接受。
    默认正则保留预发布/构建段，使 Codex 的 ``0.174.0-alpha.17`` 完整入库。
    """
    vp = (definition or {}).get("version_probe")
    if not vp:
        vp = ((definition or {}).get("discovery") or {}).get("version_probe")
    vp = vp if isinstance(vp, dict) else {}
    args = vp.get("args") or ["--version"]
    parse = vp.get("parse") or _DEFAULT_VERSION_PARSE
    cache_key = _probe_cache_key(executable, list(args), str(parse))
    now = time.monotonic()
    with _VERSION_PROBE_LOCK:
        cached = _VERSION_PROBE_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _VERSION_PROBE_TTL_SECONDS:
            return cached[1]
    try:
        out = subprocess.run(
            [executable, *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15,
            env=scrub_agent_env(dict(os.environ), allow_run_token=False))
    except Exception:  # noqa: BLE001
        return None
    text = (out.stdout or "") + (out.stderr or "")
    version = None
    if parse.startswith("regex:"):
        m = re.search(parse[len("regex:"):], text)
        if m:
            version = m.group(1)
    if version is None:
        # 探针正则未命中（或自定义格式）时提取完整版本，而不是截断到 x.y.z。
        version = normalize_version(text)
        if not version:
            version = text.strip().splitlines()[0][:80] if text.strip() else None
    with _VERSION_PROBE_LOCK:
        _VERSION_PROBE_CACHE[cache_key] = (now, version)
    return version


class ClaudeCodeCanaryAdapter:
    """Claude Code：要求用 Bash 工具写 nonce 文件。"""

    runtime_id = "claude-code"

    def cli_version(self, executable: str, definition: dict) -> str | None:
        return _probe_cli_version(executable, definition)

    def command(self, executable: str, *, nonce: str,
                definition: dict | None = None) -> list[str]:
        prompt = (
            "Use the Bash tool to run exactly this shell command once: "
            f"`printf %s {nonce} > {MARKER_PREFIX}{nonce}`. "
            "Do not create the file by any other means and do not use other tools. "
            "After it succeeds, reply DONE."
        )
        # SpawnRequest.executable 已经承载 CLI 路径；args 只放参数，避免
        # 生成 `claude claude -p ...` 把路径当成 prompt。
        _ = executable
        return [
            "-p", prompt,
            "--allowedTools", "Bash",
            "--permission-mode", config.DEFAULT_PERMISSION_MODE,
            "--output-format", "stream-json",
            "--verbose",
        ]

    def verify(self, probe_dir: Path, nonce: str, output: str,
               returncode: int | None) -> tuple[bool, str]:
        marker = probe_dir / f"{MARKER_PREFIX}{nonce}"
        try:
            actual = marker.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            actual = ""
        if actual == nonce:
            return True, "Bash tool executed inside the sandbox"
        tail = _tail(output)
        if returncode not in (None, 0):
            return False, f"runtime exited {returncode}; Bash tool did not produce the marker. {tail}".strip()
        return False, (
            "runtime exited 0 but the Bash tool did not run (silent degradation). "
            + tail).strip()


def _host_system() -> str:
    """宿主 OS 名；独立成函数便于测试注入 Windows 语义。"""
    return platform.system()


def _is_windows_system(system: str | None = None) -> bool:
    os_name = _host_system() if system is None else system
    return str(os_name or "").strip().lower() == "windows"


def marker_command(nonce: str, *, system: str | None = None) -> str:
    """写 nonce 标记的 shell 命令（prompt 与测试共用唯一来源）。

    Codex CLI 的 shell 工具在 Windows 上是 PowerShell，没有 ``printf``；
    必须改用 ``Set-Content`` 才能真正写出文件。其它平台保持 POSIX 形式。
    默认按宿主 OS 选择——运行时金丝雀在 Windows 上经原生进程后端启动，
    Codex 的 shell 工具随之为 PowerShell。
    """
    marker = f"{MARKER_PREFIX}{nonce}"
    if _is_windows_system(system):
        return (f"Set-Content -LiteralPath {marker} -Value {nonce} "
                f"-NoNewline -Encoding ascii")
    return f"printf %s {nonce} > {marker}"


def _command_execution_items(output: str) -> list[dict]:
    """解析 Codex JSONL 中已完成的 command_execution 事件。"""
    items: list[dict] = []
    for line in (output or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "command_execution":
            items.append(item)
    return items


def _command_text(item: dict) -> str:
    command = item.get("command")
    if isinstance(command, (list, tuple)):
        command = " ".join(str(part) for part in command)
    return str(command or "")


def _is_successful_command_item(item: dict) -> bool:
    return item.get("status") == "completed" and item.get("exit_code") == 0


def _has_successful_command_event(output: str) -> bool:
    """Codex JSONL 中是否出现写入了 canary 标记的成功命令事件。"""
    return any(
        _is_successful_command_item(item) and MARKER_PREFIX in _command_text(item)
        for item in _command_execution_items(output))


def _failed_canary_command_item(output: str) -> dict | None:
    """命令确实执行、但未成功完成的 canary command 事件（诊断用）。

    与"没调用 shell 工具"区分开：事件存在说明模型调用了工具，只是命令
    （非零退出或状态未完成）没有写出标记文件。
    """
    for item in _command_execution_items(output):
        if MARKER_PREFIX not in _command_text(item):
            continue
        if _is_successful_command_item(item):
            continue
        return item
    return None


class CodexCanaryAdapter:
    """Codex CLI：要求 shell 工具写 nonce 文件，且 JSONL 事件证明命令执行成功。"""

    runtime_id = "codex-cli"

    def cli_version(self, executable: str, definition: dict) -> str | None:
        return _probe_cli_version(executable, definition)

    def command(self, executable: str, *, nonce: str,
                definition: dict | None = None) -> list[str]:
        shell_label = ("PowerShell command" if _is_windows_system()
                       else "shell command")
        prompt = (
            f"Use the shell tool to run exactly this {shell_label} once: "
            f"`{marker_command(nonce)}`. "
            "Do not create the file by any other means and do not use apply_patch "
            "or other tools. After it succeeds, reply DONE."
        )
        _ = executable
        canary = (definition or {}).get("canary") or {}
        args = canary.get("args") or [
            "exec", "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox", "--json",
            "{{ prompt }}",
        ]
        return [
            re.sub(r"\{\{\s*prompt\s*\}\}", lambda _m: prompt, str(arg))
            for arg in args
        ]

    def verify(self, probe_dir: Path, nonce: str, output: str,
               returncode: int | None) -> tuple[bool, str]:
        marker = probe_dir / f"{MARKER_PREFIX}{nonce}"
        try:
            actual = marker.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            actual = ""
        marker_ok = actual == nonce
        command_ok = _has_successful_command_event(output)
        if marker_ok and command_ok:
            return True, "shell command executed inside the sandbox"
        tail = _tail(output)
        if not marker_ok:
            # 先看工具是否其实被调用：命令事件存在但失败，说明是命令执行失败，
            # 而不是模型没调用 shell 工具的静默降级。
            failed = _failed_canary_command_item(output)
            if failed is not None:
                status = failed.get("status") or "incomplete"
                return False, (
                    "the shell tool ran the canary command but it failed "
                    f"(status={status}, exit_code={failed.get('exit_code')}); "
                    f"the marker was not written. {tail}").strip()
            if command_ok:
                # 事件自报成功却没有标记文件：副作用与证据矛盾，仍判失败。
                return False, (
                    "a successful command_execution event was reported but the "
                    f"marker {MARKER_PREFIX}{nonce} is missing; treat the runtime "
                    f"as unavailable. {tail}").strip()
            if returncode not in (None, 0):
                return False, (
                    f"runtime exited {returncode}; the shell tool did not produce "
                    f"the marker. {tail}").strip()
            return False, (
                "runtime exited 0 but the shell tool did not run (silent degradation). "
                + tail).strip()
        return False, (
            "marker exists but no successful command_execution event was reported; "
            "the file may have been created by another tool. " + tail).strip()


_ADAPTERS: dict[str, CanaryAdapter] = {
    ClaudeCodeCanaryAdapter.runtime_id: ClaudeCodeCanaryAdapter(),
    CodexCanaryAdapter.runtime_id: CodexCanaryAdapter(),
}


def adapter_for(runtime_id: str) -> CanaryAdapter | None:
    return _ADAPTERS.get(str(runtime_id or ""))


def os_tag() -> str:
    return f"{platform.system()}-{platform.release()}"


def _tail(text: str, limit: int = 800) -> str:
    text = (text or "").strip()
    return text[-limit:]


def _safe(value: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or "unknown"))[:80] or "unknown"


def key_parts(runtime_id: str, cli_version: str | None, policy_digest: str,
              sandbox_backend: str, *, os_name: str | None = None,
              env_contract: str | None = None) -> dict[str, str]:
    return {
        "runtime_id": str(runtime_id),
        "cli_version": str(cli_version or "unknown"),
        "policy_digest": str(policy_digest or ""),
        "os": str(os_name or os_tag()),
        "sandbox_backend": str(sandbox_backend or "unknown"),
        # 取当前代码的环境契约版本（调用时读取，便于升级/测试观察版本变化）。
        "env_contract": str(
            ENV_CONTRACT_VERSION if env_contract is None else env_contract),
    }


def _row_to_result(row) -> dict:
    d = dict(row)
    d["ok"] = bool(d.get("ok"))
    d["skipped"] = bool(d.get("skipped"))
    d["cached"] = True
    return d


def load_cached(conn, parts: dict[str, str]) -> dict | None:
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM runtime_canaries WHERE runtime_id=? AND cli_version=? "
            "AND policy_digest=? AND os=? AND sandbox_backend=? AND env_contract=?",
            (parts["runtime_id"], parts["cli_version"], parts["policy_digest"],
             parts["os"], parts["sandbox_backend"], parts["env_contract"]),
        ).fetchone()
    except Exception:  # noqa: BLE001 —— 旧库没有表时按未缓存处理
        return None
    return _row_to_result(row) if row is not None else None


def load_latest(conn, runtime_id: str) -> dict | None:
    """最近一次金丝雀（不看版本键）；能力矩阵用于展示可能已过期的结果。"""
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM runtime_canaries WHERE runtime_id=? "
            "ORDER BY checked_at DESC, rowid DESC LIMIT 1", (runtime_id,),
        ).fetchone()
    except Exception:  # noqa: BLE001
        return None
    return _row_to_result(row) if row is not None else None


def _store(conn, result: dict) -> None:
    if conn is None:
        return
    parts = result["key_parts"]
    uid = "canary_" + hashlib.sha256(
        json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    try:
        conn.execute(
            "INSERT INTO runtime_canaries "
            "(id, runtime_id, cli_version, policy_digest, os, sandbox_backend, "
            " env_contract, ok, skipped, detail, output_tail, duration_ms, checked_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(runtime_id, cli_version, policy_digest, os, sandbox_backend) "
            "DO UPDATE SET env_contract=excluded.env_contract, ok=excluded.ok, "
            "skipped=excluded.skipped, detail=excluded.detail, "
            "output_tail=excluded.output_tail, duration_ms=excluded.duration_ms, "
            "checked_at=excluded.checked_at",
            (uid, parts["runtime_id"], parts["cli_version"], parts["policy_digest"],
             parts["os"], parts["sandbox_backend"], parts["env_contract"],
             1 if result["ok"] else 0, 1 if result.get("skipped") else 0,
             result.get("detail"), result.get("output_tail"),
             result.get("duration_ms"), result["checked_at"]),
        )
        conn.commit()
    except Exception:  # noqa: BLE001 —— 缓存失败不改变金丝雀结论
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass


def runtime_info(conn, runtime_id: str) -> dict:
    """解析运行时可执行文件/版本；DB 行优先，回退内置/用户 YAML。"""
    from ..services import runtime as runtime_service

    definition = runtime_service.load_definitions().get(runtime_id) or {}
    row = runtime_service.get(conn, runtime_id) if conn is not None else None
    row = row or {}
    executable = (
        row.get("executable_path")
        or definition.get("executable")
        or definition.get("executable_path")
    )
    if not executable:
        # 新装/未 discover 的运行时：按 YAML 发现策略找一次，避免自检假阴性。
        strategies = (definition.get("discovery") or {}).get("strategies") or []
        try:
            executable = runtime_service._resolve_executable(strategies)
        except Exception:  # noqa: BLE001
            executable = None
    executable = runtime_service.effective_executable(executable) or executable or runtime_id
    version = row.get("detected_version")
    return {
        "runtime_id": runtime_id,
        "display_name": row.get("display_name") or definition.get("display_name") or runtime_id,
        "executable": executable,
        "detected_version": version,
        "definition": definition,
        "status": row.get("status"),
    }


def _execute(conn, *, runtime_id: str, info: dict, adapter: CanaryAdapter,
             backend, env_base: dict[str, str] | None,
             timeout: float) -> dict:
    probe_root = Path(config.SANDBOX_PROBES_DIR) / _safe(getattr(backend, "name", "host")) \
        / f"{_safe(runtime_id)}-{uuid.uuid4().hex[:10]}"
    instance_dir = probe_root / "inst"
    started = time.monotonic()
    nonce = uuid.uuid4().hex[:16]
    output = ""
    code: int | None = None
    try:
        probe_root.mkdir(parents=True, exist_ok=True)
        instance_dir.mkdir(parents=True, exist_ok=True)
        home, tmp = sandbox_env.prepare_home(
            str(probe_root), None, str(instance_dir))
        base = dict(os.environ) if env_base is None else dict(env_base)
        # 与角色进程同一契约：先剥人类认证变量，再重定向 HOME/TMP/缓存并剥宿主会话变量。
        role_env = sandbox_env.apply_standard_env(
            scrub_agent_env(base, allow_run_token=False), home=home, tmp=tmp,
            inject_claude_auth=runtime_id == "claude-code",
            runtime_id=runtime_id)
        role_env["ANVIL_SANDBOX_CANARY"] = "1"
        args = adapter.command(
            info["executable"], nonce=nonce, definition=info.get("definition"))
        req = SpawnRequest(
            executable=info["executable"], args=args, cwd=str(probe_root),
            env=role_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, instance_id="canary",
            instance_dir=str(instance_dir), workspace_path=str(probe_root),
            role_slug="canary",
        )
        sp = backend.spawn_stdio(req)
        proc = sp.popen
        try:
            raw, _ = proc.communicate(timeout=timeout)
            output = decode_child_output(raw or b"")
            code = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                backend.kill(proc, graceful=False)
            except Exception:  # noqa: BLE001
                pass
            return {
                "ok": False,
                "detail": f"canary timed out after {int(timeout)}s",
                "output_tail": _tail(output),
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
        ok, detail = adapter.verify(probe_root, nonce, output, code)
        return {
            "ok": bool(ok),
            "detail": detail,
            "output_tail": _tail(output),
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    finally:
        shutil.rmtree(probe_root, ignore_errors=True)


def run_canary(conn, runtime_id: str | None = None, *,
               policy: SandboxPolicy | None = None,
               force: bool = False,
               backend=None,
               adapter: CanaryAdapter | None = None,
               env_base: dict[str, str] | None = None,
               os_name: str | None = None,
               timeout: float | None = None) -> dict:
    """运行/读取金丝雀；``force=True`` 忽略缓存。

    返回字段：runtime_id, ok, skipped, detail, output_tail, duration_ms,
    checked_at, cached, key_parts。
    """
    runtime_id = str(runtime_id or config.DEFAULT_RUNTIME)
    info = runtime_info(conn, runtime_id)
    if timeout is None:
        # 运行时可在 YAML 的 canary.timeout_seconds 覆盖默认值（Codex 模型调用更慢）。
        timeout = float(
            ((info.get("definition") or {}).get("canary") or {}).get(
                "timeout_seconds") or CANARY_TIMEOUT_SECONDS)
    chosen_adapter = adapter if adapter is not None else adapter_for(runtime_id)
    # 以真实 CLI 版本为准：DB 的 detected_version 可能停留在升级前，不能让它
    # 把“CLI 升级”藏在同一个缓存键后面。
    version = None
    if chosen_adapter is not None:
        try:
            version = chosen_adapter.cli_version(
                info["executable"], info["definition"])
        except Exception:  # noqa: BLE001 —— 版本探测失败回退 DB 值
            version = None
    version = version or info.get("detected_version") or "unknown"
    if backend is None:
        from ..services import sandbox as sandbox_service
        backend = sandbox_service.get_backend()
    backend_name = str(getattr(backend, "name", "unknown"))
    # 与 dispatch/advance 使用同一个策略解析入口，保证缓存键一致。
    policy_obj = policy or resolve_for_run({}, None)
    parts = key_parts(runtime_id, version, policy_obj.policy_digest, backend_name,
                      os_name=os_name)
    if not force:
        cached = load_cached(conn, parts)
        if cached is not None:
            cached["key_parts"] = parts
            return cached

    if config.SANDBOX_MODE == "host-unsafe":
        result = {
            "ok": False, "skipped": True,
            "detail": ("host-unsafe 是开发/排障模式，不能作为运行时可用性证据；"
                       "请用标准沙箱后端运行金丝雀。"),
            "output_tail": "", "duration_ms": 0,
        }
    elif not info.get("executable") or not Path(info["executable"]).exists() \
            and not shutil.which(info["executable"]):
        result = {
            "ok": False, "skipped": False,
            "detail": (f"未找到运行时 {runtime_id} 的可执行文件 "
                       f"({info.get('executable') or 'unset'})；先发现/注册运行时，"
                       "再运行 anvil sandbox self-check --force。"),
            "output_tail": "", "duration_ms": 0,
        }
    elif chosen_adapter is None:
        result = {
            "ok": False, "skipped": False,
            "detail": (f"运行时 {runtime_id} 还没有金丝雀适配器；"
                       "在 anvil/sandbox/canary.py 注册 CanaryAdapter 后才能派发。"),
            "output_tail": "", "duration_ms": 0,
        }
    else:
        try:
            result = _execute(
                conn, runtime_id=runtime_id, info=info, adapter=chosen_adapter,
                backend=backend, env_base=env_base, timeout=float(timeout))
        except Exception as exc:  # noqa: BLE001 —— 启动器异常也要转成可见失败
            result = {
                "ok": False, "skipped": False,
                "detail": f"canary launch failed: {exc!r}",
                "output_tail": "", "duration_ms": 0,
            }
    result.update({
        "runtime_id": runtime_id,
        "cli_version": parts["cli_version"],
        "checked_at": now_iso(),
        "key_parts": parts,
        "cached": False,
    })
    result.setdefault("skipped", False)
    _store(conn, result)
    return result
