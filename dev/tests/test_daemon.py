"""常驻角色运行时：同一进程复用、忙时排队、空闲退出后 --resume 恢复同一会话。"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time

import pytest

from anvil import config
from anvil.db import connect, open_conn

pytest.importorskip("anvil.graph")
from anvil.services import runs as runs_service  # noqa: E402
from anvil.services import tasks as tasks_service  # noqa: E402
from anvil.services.daemon import (  # noqa: E402
    DaemonManager, _Queued, _SpawnSpec, _clean_env, frame_user_message,
)

FAKE_RUNTIME = '''
import json, os, sys, time
mode = "resume" if "--resume" in sys.argv else "new"
sid = sys.argv[sys.argv.index("--resume" if mode == "resume" else "--session-id") + 1]
with open(os.environ["FAKE_ARGV_LOG"], "a") as f:
    f.write(mode + " " + sid + "\\n")
init_model = os.environ.get("FAKE_MODEL", "fake-1m")
switch_model = os.environ.get("FAKE_SWITCH_MODEL", "")
result_usage = os.environ.get("FAKE_RESULT_USAGE", "")
context_tokens = int(os.environ.get("FAKE_CONTEXT_TOKENS", "0"))
turn_delay = float(os.environ.get("FAKE_TURN_DELAY", "0.2"))
context_error = os.environ.get("FAKE_CONTEXT_ERROR", "")
attachment_chars = int(os.environ.get("FAKE_ATTACHMENT_CHARS", "0"))
result_text = os.environ.get("FAKE_RESULT_TEXT", "OK")
tool_error = os.environ.get("FAKE_TOOL_ERROR", "")
warn_line = os.environ.get("FAKE_WARN_LINE", "")
exit_once_file = os.environ.get("FAKE_EXIT_ONCE_FILE", "")
exit_after = float(os.environ.get("FAKE_EXIT_AFTER", "0"))
api_error = os.environ.get("FAKE_API_ERROR", "")
print(json.dumps({"type": "system", "subtype": "init", "session_id": sid,
                  "model": init_model}), flush=True)
if warn_line:
    print(warn_line, flush=True)
turn = 0
for line in sys.stdin:
    turn += 1
    if exit_once_file and not os.path.exists(exit_once_file):
        release = os.environ.get("FAKE_EXIT_RELEASE_FILE")
        if release:
            deadline = time.monotonic() + 15
            while not os.path.exists(release):
                if time.monotonic() >= deadline:
                    raise TimeoutError("test did not release queued exit")
                time.sleep(0.01)
        if exit_after:
            time.sleep(exit_after)
        open(exit_once_file, "w").close()
        break
    if api_error:
        print(json.dumps({"type": "assistant", "isApiErrorMessage": True, "message": {
            "model": "<synthetic>",
            "content": [{"type": "text", "text": api_error}]}}), flush=True)
        time.sleep(30)
        continue
    time.sleep(turn_delay)
    model = switch_model if (switch_model and turn >= 2) else init_model
    usage = {"input_tokens": 10, "output_tokens": 2}
    if context_tokens:
        usage = {"input_tokens": 1, "cache_read_input_tokens": context_tokens - 1,
                 "output_tokens": 2}
    print(json.dumps({"type": "assistant", "message": {
        "model": model,
        "content": [
            {"type": "text", "text": "working"},
            {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}],
        "usage": usage}}), flush=True)
    if context_error == "plain":
        print("Prompt is too long", flush=True)
        continue
    if context_error == "synthetic":
        print(json.dumps({"type": "assistant", "isApiErrorMessage": True, "message": {
            "model": "<synthetic>",
            "content": [{"type": "text", "text": "Prompt is too long"}]}}), flush=True)
        continue
    if context_error == "result":
        print(json.dumps({"type": "result", "subtype": "error", "is_error": True,
                          "result": "Prompt is too long"}), flush=True)
        continue
    if context_error == "payload":
        print("Request too large (max 32mb): accumulated images and attachments "
              "in the conversation pushed the request over the limit. "
              "Remove older images or compact the conversation.", flush=True)
        continue
    tool_content = "file.txt"
    if attachment_chars:
        tool_content = [
            {"type": "text", "text": "file.txt"},
            {"type": "image", "source": {"type": "base64",
                                         "media_type": "image/png",
                                         "data": "A" * attachment_chars}},
        ]
    print(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "content": tool_content}]}}), flush=True)
    if tool_error:
        print(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "is_error": True,
             "content": [{"type": "text", "text": tool_error}]}]}}), flush=True)
        time.sleep(30)
        continue
    result = {"type": "result", "subtype": "success", "result": result_text}
    if result_usage:
        result["usage"] = json.loads(result_usage)
    print(json.dumps(result), flush=True)
'''


def test_frame_format():
    assert frame_user_message("hi") == (
        '{"type": "user", "message": {"role": "user", "content": '
        '[{"type": "text", "text": "hi"}]}}\n')


def test_clean_env_drops_session_identity_but_keeps_cli_config(monkeypatch):
    """只屏蔽编排器会话身份；CLAUDE_CODE_* 配置项（自动压缩窗口等）必须传给角色。"""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent-session")
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", "parent-token")
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    monkeypatch.setenv("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "786432")
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "max")
    env = _clean_env({})
    assert "CLAUDE_CODE_SESSION_ID" not in env
    assert "CLAUDE_CODE_MESSAGING_TOKEN" not in env
    assert "CLAUDE_CODE_CHILD_SESSION" not in env
    assert env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "786432"
    assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "max"


def test_clean_env_forces_utf8_on_windows(monkeypatch):
    """父环境/ runtime env 里的旧编码设置不能覆盖 UTF-8 强制值。"""
    import anvil.util as util

    monkeypatch.setattr(util, "_is_windows", lambda: True)
    monkeypatch.setenv("PYTHONIOENCODING", "gbk")
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONLEGACYWINDOWSSTDIO", "1")
    env = _clean_env({})
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"
    assert "PYTHONLEGACYWINDOWSSTDIO" not in env


def test_persistent_claude_env_sets_native_auto_compact(tmp_path, monkeypatch):
    """#362: persistent Claude runs disable 1M mode and bound auto-compact width."""
    from anvil.graph import nodes
    from anvil.services import roles

    conn = connect(str(tmp_path / "env.db"))
    roles.ensure_onboarding(conn)
    role = roles.get(conn, "cindy")
    effective = roles.effective_config(conn, "cindy")
    monkeypatch.setattr(config, "CLAUDE_DISABLE_1M_CONTEXT", True)

    monkeypatch.setattr(config, "CLAUDE_AUTO_COMPACT_WINDOW", 120_000)
    env = nodes._render_persistent(
        conn, {"role_slug": "cindy"}, {"id": "T1"}, effective, role,
        str(tmp_path / "ws"))[4]
    assert env["CLAUDE_CODE_DISABLE_1M_CONTEXT"] == "1"
    # Never below 150K: repeated compaction is more expensive than the budget.
    assert env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "150000"

    monkeypatch.setattr(config, "CLAUDE_AUTO_COMPACT_WINDOW", 250_000)
    env = nodes._render_persistent(
        conn, {"role_slug": "cindy"}, {"id": "T1"}, effective, role,
        str(tmp_path / "ws"))[4]
    assert env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "250000"
    conn.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AGENTS_DIR", tmp_path / "agents")
    fake = tmp_path / "fake_runtime.py"
    fake.write_text(FAKE_RUNTIME, encoding="utf-8")
    log = tmp_path / "argv.log"
    db_path = str(tmp_path / "t.db")
    conn = connect(db_path)
    mgr = DaemonManager(db_path, enabled=True, idle_release_minutes=60)
    yield conn, mgr, fake, log
    try:
        mgr.shutdown()
    except Exception:  # noqa: BLE001
        pass
    conn.close()


def _wait(predicate, timeout=6.0):
    # Monotonic: wall-clock jumps on shared/VM hosts must not expire the wait.
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def _run_status(db_path, rid):
    c = open_conn(db_path)
    try:
        r = runs_service.get_run(c, rid)
        return r["status"] if r else None
    finally:
        c.close()


def _deliver(mgr, conn, fake, log, run_id, text="hello", task_id=None,
             slice_key=None, extra_env=None):
    runs_service.set_status(conn, run_id, "running")  # 等价于 resume→spawn 的状态流转
    env = {"FAKE_ARGV_LOG": str(log), **(extra_env or {})}
    args = {
        "executable": sys.executable,
        "args_new": [str(fake), "--session-id", "{{session_id}}"],
        "args_resume": [str(fake), "--resume", "{{session_id}}"],
        "ctx": {},
        "cwd": str(fake.parent),
        "env": env,
        "prompt": text,
        "run_id": run_id,
        "task_id": task_id,
        "slice_key": slice_key,
    }
    return mgr.ensure_and_deliver(conn, "qa-role", **args)


def test_result_usage_does_not_overwrite_context_size(env):
    """result.usage 是会话累计消耗，不是当前上下文大小；不能覆盖 assistant 实测值。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first", extra_env={
        "FAKE_RESULT_USAGE": json.dumps({
            "input_tokens": 5_000_000,
            "cache_read_input_tokens": 9_000_000,
            "output_tokens": 2,
        }),
    })
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    assert mgr.status("qa-role")["context_tokens"] == 10
    # Token 记账只认 result：input 不重复累计，output 不再为 0。
    check = open_conn(mgr.db_path)
    try:
        rows = check.execute(
            "SELECT input_tokens, output_tokens, cache_read_tokens FROM token_usage"
        ).fetchall()
    finally:
        check.close()
    assert len(rows) == 1
    assert rows[0]["input_tokens"] == 5_000_000
    assert rows[0]["cache_read_tokens"] == 9_000_000
    assert rows[0]["output_tokens"] == 2


def test_hard_context_threshold_rotates_before_api_error(env):
    """单轮工具循环内上下文接近窗口时，主动换新会话，而不是等 API 报错。"""
    conn, mgr, fake, log = env
    seen: list[tuple] = []
    mgr.on_context_overflow = lambda role, run_id, reason: seen.append((role, run_id, reason))
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_CONTEXT_TOKENS": "950000"})
    assert _wait(lambda: seen), "应触发上下文硬阈值回调"
    assert seen[0][0] == "qa-role"
    assert seen[0][1] == run["id"]
    assert seen[0][2] == "threshold"
    assert _wait(lambda: mgr.status("qa-role")["alive"] is False)
    assert mgr._role("qa-role").cic_pending is True


@pytest.mark.parametrize("mode", ["plain", "synthetic", "result"])
def test_context_overflow_error_forms_trigger_recovery(env, mode):
    """各 CLI 输出形态（裸文本 / synthetic assistant / result）都要识别为溢出。"""
    conn, mgr, fake, log = env
    seen: list[tuple] = []
    mgr.on_context_overflow = lambda role, run_id, reason: seen.append((role, run_id, reason))
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_CONTEXT_ERROR": mode})
    assert _wait(lambda: seen), f"{mode} 形态未触发溢出恢复"
    assert seen[0][1] == run["id"]
    assert seen[0][2] == "api_error"
    assert mgr._role("qa-role").cic_pending is True


def test_context_rotation_saves_knowledge_snapshot(env, monkeypatch):
    """换会话前自动把任务决策/进度写入 notes/knowledge，供新会话恢复判断依据。"""
    # Keep the measured context between the CIC threshold and the hard limit:
    # 120K with a 100K CIC override rotates at the turn boundary (#362).
    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 100_000)
    conn, mgr, fake, log = env
    now = "2026-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T-K','OpenSSL audit','in_progress',?,?)", (now, now))
    conn.execute(
        "INSERT INTO workflows (id,task_id,definition_json,status,created_at,updated_at) "
        "VALUES ('W-K','T-K','{}','running',?,?)", (now, now))
    conn.execute(
        "INSERT INTO workflow_steps "
        "(workflow_id,step_id,title,role_slug,status,summary,updated_at) "
        "VALUES ('W-K','S1','基线核查','qa-role','approved','S1 通过：72 字段一致',?)",
        (now,))
    conn.commit()
    tasks_service.comment(conn, "T-K", "qa-role", "关键结论：strict 口径")

    run = runs_service.create_run(conn, "qa-role", task_id="T-K")
    _deliver(mgr, conn, fake, log, run["id"], "first", task_id="T-K",
             extra_env={"FAKE_CONTEXT_TOKENS": "120000"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")

    files = list((config.AGENTS_DIR / "qa-role" / "notes" / "knowledge").glob("**/*.md"))
    assert files, "高水位换会话前应写入知识快照"
    body = files[0].read_text(encoding="utf-8")
    assert "关键结论：strict 口径" in body
    assert "S1 通过：72 字段一致" in body


def test_payload_error_triggers_fresh_cic(env):
    """request too large (32MB 图片/附件) 也要识别，并换新会话。"""
    conn, mgr, fake, log = env
    seen: list[tuple] = []
    mgr.on_context_overflow = lambda role, run_id, reason: seen.append((role, run_id, reason))
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_CONTEXT_ERROR": "payload"})
    assert _wait(lambda: seen), "payload 超限应触发恢复"
    assert seen[0][1] == run["id"]
    assert seen[0][2] == "payload"
    assert mgr._role("qa-role").cic_pending is True
    assert mgr._role("qa-role").session_id is None  # 强制新会话，不能再 resume


def test_payload_guard_rotates_before_api_error(env, monkeypatch):
    """累计图片/附件达到阈值时主动换会话，不等 32MB 报错。"""
    monkeypatch.setattr(config, "PAYLOAD_HARD_RESET_CHARS", 1000)
    conn, mgr, fake, log = env
    seen: list[tuple] = []
    mgr.on_context_overflow = lambda role, run_id, reason: seen.append((role, run_id, reason))
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_ATTACHMENT_CHARS": "2000"})
    assert _wait(lambda: seen), "附件累计超阈值应主动轮换"
    assert seen[0][2] == "payload"
    assert mgr._role("qa-role").cic_pending is True


def test_new_session_clears_payload_counter(env, monkeypatch):
    monkeypatch.setattr(config, "PAYLOAD_HARD_RESET_CHARS", 10_000_000)
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_ATTACHMENT_CHARS": "5000"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    assert mgr._role("qa-role").payload_chars >= 5000
    mgr.reset_session("qa-role", cic=True)
    _deliver(mgr, conn, fake, log, run["id"], "second")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    assert mgr._role("qa-role").payload_chars == 0


def test_api_error_adapts_context_window_downward(env):
    """API 报错说明真实窗口可能更小：按最后成功上下文收紧阈值，避免反复撞墙。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    # 140K stays below the 148K hard limit so the raw API error path runs.
    _deliver(mgr, conn, fake, log, run["id"], "first", extra_env={
        "FAKE_CONTEXT_TOKENS": "140000",
        "FAKE_CONTEXT_ERROR": "plain",
    })
    assert _wait(lambda: mgr._role("qa-role").cic_pending is True)
    st = mgr.status("qa-role")
    assert st["active_context_window"] == 133_000
    assert st["hard_limit_tokens"] < 133_000


def test_synthetic_api_error_stops_process_fast(env):
    """网络/API synthetic 错误不能按上下文轮换后继续挂着；应快速结束进程。"""
    conn, mgr, fake, log = env
    overflow: list[tuple] = []
    mgr.on_context_overflow = lambda role, run_id, reason: overflow.append(
        (role, run_id, reason))
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first", extra_env={
        "FAKE_API_ERROR": "API Error: Can't reach the API server (ENOTFOUND)",
    })
    assert _wait(lambda: not mgr.status("qa-role")["alive"], timeout=5), (
        "API 错误后进程不应继续挂起")
    assert overflow == []
    session_log = config.AGENTS_DIR / "qa-role" / "logs" / "role-session.log"
    assert "transient API error" in session_log.read_text(encoding="utf-8")


def test_clear_run_clears_terminal_role_state(env):
    """run 被标失败后，必须清掉 role 的 busy/current_run，避免 UI 显示进行中。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first", extra_env={
        "FAKE_TURN_DELAY": "5",
    })
    assert _wait(lambda: mgr.status("qa-role")["status"] == "busy", timeout=2)
    assert mgr.clear_run("qa-role", run["id"]) is True
    st = mgr.status("qa-role")
    assert st["alive"] is False
    assert st["status"] == "dead"
    assert st["current_run_id"] is None
    assert st["current_task_id"] is None
    assert st["busy_since"] is None


def test_context_phrases_in_normal_output_do_not_trigger_recovery(env):
    """警告/最终回答里提到上下文措辞不能误判为溢出（否则正常会话会被反复终止）。"""
    conn, mgr, fake, log = env
    seen: list[tuple] = []
    mgr.on_context_overflow = lambda role, run_id, reason: seen.append((role, run_id, reason))
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first", extra_env={
        "FAKE_WARN_LINE": (
            "Claude Code doesn't recognize the model, so it assumes a context "
            "window of 1000000 tokens."),
        "FAKE_RESULT_TEXT": (
            "分析结论：prompt is too long 是上下文窗口 it assumes 导致的。"),
    })
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    assert seen == []
    assert mgr.status("qa-role")["alive"] is True


def test_high_context_after_turn_starts_fresh_session_next_wake(env, monkeypatch):
    """轮次结束时已过高水位：主动释放进程，下一次唤醒用 CIC 新会话，不续用大上下文。"""
    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 100_000)
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_CONTEXT_TOKENS": "120000"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    assert _wait(lambda: mgr.status("qa-role")["alive"] is False), "高水位应释放进程"
    assert mgr._role("qa-role").cic_pending is True

    # #362/#358: rotation releases the session, so the next wake is cold even
    # with an empty queue; the audit must not report cold_next=False then.
    audit_conn = open_conn(mgr.db_path)
    try:
        row = audit_conn.execute(
            "SELECT payload_json FROM audit WHERE role_slug='qa-role' "
            "AND action='session.context_rotation' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        audit_conn.close()
    assert row is not None
    payload = json.loads(row["payload_json"])
    assert payload["queue_len"] == 0
    assert payload["cold_next"] is True

    _deliver(mgr, conn, fake, log, run["id"], "second",
             extra_env={"FAKE_CONTEXT_TOKENS": "120000"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    modes = [line.split()[0] for line in log.read_text().splitlines()]
    sids = [line.split()[1] for line in log.read_text().splitlines()]
    assert modes == ["new", "new"]
    assert sids[0] != sids[1]


def test_turn_end_rotation_flushes_queued_wake_cold(env, monkeypatch):
    """#362: a non-empty wake queue must not block rotation; the next wake is cold."""
    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 100_000)
    conn, mgr, fake, log = env
    first = runs_service.create_run(conn, "qa-role", task_id=None)
    second = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, first["id"], "first",
             extra_env={"FAKE_CONTEXT_TOKENS": "120000",
                        "FAKE_TURN_DELAY": "1.0"})
    # Queue the second wake while the first turn is still running.
    delivery = _deliver(mgr, conn, fake, log, second["id"], "second",
                        extra_env={"FAKE_CONTEXT_TOKENS": "120000"})
    assert delivery["queued"] is True
    assert _wait(lambda: _run_status(mgr.db_path, second["id"]) == "suspended",
                 timeout=10)

    modes = [line.split()[0] for line in log.read_text().splitlines()]
    sids = [line.split()[1] for line in log.read_text().splitlines()]
    assert modes[:2] == ["new", "new"], modes
    assert sids[0] != sids[1]
    c = open_conn(mgr.db_path)
    try:
        row = c.execute(
            "SELECT 1 FROM audit WHERE role_slug='qa-role' "
            "AND action='session.context_rotation' LIMIT 1").fetchone()
    finally:
        c.close()
    assert row is not None, "rotation decision must be observable"


def test_same_process_reused_and_resume_after_exit(env):
    conn, mgr, fake, log = env
    db_path = mgr.db_path
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    runs_service.set_status(conn, run["id"], "running")  # 等价于 spawn_node 的状态流转

    # The Run is suspended before the reader retires the active turn. Observe
    # both boundaries within the same deadline before reusing the process.
    def turn_idle():
        return (_run_status(db_path, run["id"]) == "suspended"
                and mgr.status("qa-role")["status"] == "idle")

    # 第一次唤醒：新建会话进程
    _deliver(mgr, conn, fake, log, run["id"], "first")
    assert _wait(turn_idle), "一轮结束应转 suspended"
    st1 = mgr.status("qa-role")
    assert st1["alive"] and st1["status"] == "idle"
    assert st1["model_id"] == "fake-1m"
    # #362: a gateway [1m] alias is a 200K effective window, not 1M.
    assert st1["context_window"] == 200_000
    pid1 = st1["pid"]

    # 第二次唤醒：复用同一进程（核心要求：不新起进程）
    _deliver(mgr, conn, fake, log, run["id"], "second")
    assert _wait(turn_idle)
    st2 = mgr.status("qa-role")
    assert st2["alive"] and st2["pid"] == pid1

    # 空闲释放后再次唤醒：--resume 同一 session_id 恢复上下文
    mgr.kill("qa-role")
    assert _wait(lambda: not mgr.status("qa-role")["alive"])
    _deliver(mgr, conn, fake, log, run["id"], "third")
    assert _wait(turn_idle)
    # run 日志记录完整上下文与模型/工具交互
    c = open_conn(db_path)
    run_row = runs_service.get_run(c, run["id"])
    c.close()
    run_log = open(run_row["log_path"], encoding="utf-8").read()
    assert "USER（上下文/提示词）" in run_log and "first" in run_log
    assert "[tool_use] Bash" in run_log
    assert "[tool_result] file.txt" in run_log
    assert "[result]" in run_log

    modes = [line.split()[0] for line in log.read_text().splitlines()]
    assert modes == ["new", "resume"]
    sids = {line.split()[1] for line in log.read_text().splitlines()}
    assert len(sids) == 1  # 同一会话 id


def _session_row(db_path, role="qa-role"):
    c = open_conn(db_path)
    try:
        return c.execute(
            "SELECT session_id, status FROM role_sessions WHERE role_slug=?", (role,)
        ).fetchone()
    finally:
        c.close()


def _deliver_script(mgr, conn, script, log, run_id, text="hello"):
    runs_service.set_status(conn, run_id, "running")
    return mgr.ensure_and_deliver(
        conn, "qa-role",
        executable=sys.executable,
        args_new=[str(script), "--session-id", "{{session_id}}"],
        args_resume=[str(script), "--resume", "{{session_id}}"],
        ctx={}, cwd=str(script.parent), env={"FAKE_ARGV_LOG": str(log)},
        prompt=text, run_id=run_id, task_id=None,
    )


def test_reset_session_starts_new_context(env):
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    sid1 = mgr.status("qa-role")["session_id"]

    mgr.reset_session("qa-role")
    assert _wait(lambda: not mgr.status("qa-role")["alive"])
    row = _session_row(mgr.db_path)
    assert row["session_id"] == ""
    assert row["status"] == "dead"

    _deliver(mgr, conn, fake, log, run["id"], "second")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    modes = [line.split()[0] for line in log.read_text().splitlines()]
    sids = [line.split()[1] for line in log.read_text().splitlines()]
    assert modes == ["new", "new"]
    assert len(set(sids)) == 2
    assert sid1 not in sids[1:]


def test_context_hint_warns_when_attachments_near_budget(env):
    """附件接近预算时，唤醒提示要提醒角色自律：别带大图、先固化结论。"""
    conn, mgr, fake, log = env
    r = mgr._role("qa-role")
    r.model_id = "test-200k"
    r.context_tokens = 100
    r.payload_chars = 9_000_000
    hint = mgr._context_hint(r, None)
    assert "图片/附件" in hint
    assert "预算" in hint
    assert "片段读取" in hint
    assert "memory/notes" in hint


def test_context_hint_only_on_task_switch_or_high_usage(env):
    conn, mgr, fake, log = env
    r = mgr._role("qa-role")
    r.model_id = "test-200k"
    r.context_tokens = 100
    r.last_task_id = "T1"
    r.last_step_id = "S1"
    assert mgr._context_hint(r, "T1") == ""

    # 200k 窗口 × 50% = 100k；120k 触发高占用提示
    r.context_tokens = 120000
    hint = mgr._context_hint(r, "T2")
    assert "上一次处理：T1 / 步骤 S1" in hint
    assert "当前任务：T2" in hint
    assert "模型窗口约 200k" in hint
    assert "Anvil 冷唤醒阈值 160k" in hint
    assert "reset-context --task T2" in hint
    assert "memory append" in hint  # 重置前先固化长期知识
    assert "任务已切换" in hint and "上下文占用较高" in hint

    same = mgr._context_hint(r, "T1")
    assert "上下文占用较高" in same
    assert "任务已切换" not in same

    # 模型池更小时，提示按保守窗口计算
    r.model_pool = ["flash-128k"]
    r.context_tokens = 70000
    pooled = mgr._context_hint(r, "T2")
    assert "按模型池/下限保守预算 128k" in pooled
    assert "Anvil 冷唤醒阈值 102k" in pooled


def test_model_switch_updates_window_and_audits(env):
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_SWITCH_MODEL": "fake-200k"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = mgr.status("qa-role")
    assert st["model_id"] == "fake-1m"
    assert st["context_window"] == 200_000

    _deliver(mgr, conn, fake, log, run["id"], "second",
             extra_env={"FAKE_SWITCH_MODEL": "fake-200k"})
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    st = mgr.status("qa-role")
    assert st["model_id"] == "fake-200k"
    assert st["served_model_id"] == "fake-200k"
    assert st["context_window"] == 200_000

    c = open_conn(mgr.db_path)
    try:
        row = c.execute(
            "SELECT payload_json FROM audit WHERE role_slug='qa-role' "
            "AND action='session.model_switch' ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        c.close()
    assert row is not None
    assert '"to": "fake-200k"' in row["payload_json"]


def test_model_variant_suffix_is_not_treated_as_switch(env):
    """init 的 deepseek-flash[1m] 与 served 的 deepseek-flash 同族，保留 200K 窗口。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    envs = {"FAKE_MODEL": "deepseek-flash[1m]",
            "FAKE_SWITCH_MODEL": "deepseek-flash"}
    _deliver(mgr, conn, fake, log, run["id"], "first", extra_env=envs)
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, run["id"], "second", extra_env=envs)
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")

    st = mgr.status("qa-role")
    assert st["model_id"] == "deepseek-flash[1m]"
    assert st["served_model_id"] == "deepseek-flash"
    assert st["context_window"] == 200_000

    c = open_conn(mgr.db_path)
    try:
        row = c.execute(
            "SELECT 1 FROM audit WHERE role_slug='qa-role' "
            "AND action='session.model_switch' LIMIT 1").fetchone()
    finally:
        c.close()
    assert row is None


def test_model_context_window_and_thresholds(env, monkeypatch):
    conn, mgr, fake, log = env
    r = mgr._role("qa-role")

    r.model_id = "deepseek-flash[1m]"
    # #362: the gateway [1m] alias is 200K; effective window stays at the budget.
    assert mgr._context_window(r) == 200_000
    assert mgr._cic_threshold(r) == 160_000
    assert mgr._hint_threshold(r) == 100_000
    assert mgr._hard_threshold(r) == 148_000
    # An explicit 1M model window is still capped by the task budget.
    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS",
                        {"deepseek-flash[1m]": 1_000_000})
    assert mgr._model_window(r.model_id) == 1_000_000
    assert mgr._context_window(r) == 200_000
    # Without a task budget the model window stands and thresholds scale with it.
    monkeypatch.setattr(config, "TASK_CONTEXT_BUDGET_TOKENS", 0)
    assert mgr._context_window(r) == 1_000_000
    assert mgr._cic_threshold(r) == 800_000
    assert mgr._hard_threshold(r) == 868_000
    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS", {})
    monkeypatch.setattr(config, "TASK_CONTEXT_BUDGET_TOKENS", 200_000)

    # 模型池里最小的模型决定保守策略窗口
    r.model_pool = ["flash-128k"]
    assert mgr._context_window(r) == 128_000
    assert mgr._cic_threshold(r) == 102_400
    assert mgr._hint_threshold(r) == 64_000
    r.model_pool = []

    # 角色级窗口下限
    r.context_window_floor = 64_000
    assert mgr._context_window(r) == 64_000
    r.context_window_floor = None

    r.model_id = "unknown-model"
    assert mgr._context_window(r) == config.DEFAULT_CONTEXT_WINDOW

    monkeypatch.setattr(config, "MODEL_CONTEXT_WINDOWS", {"custom-model": 100_000})
    r.model_id = "custom-model"
    assert mgr._context_window(r) == 100_000

    monkeypatch.setattr(config, "CIC_THRESHOLD_TOKENS", 128_000)
    assert mgr._cic_threshold(r) == 128_000


def test_reset_session_with_cic_starts_new_context(env):
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    sid1 = mgr.status("qa-role")["session_id"]

    mgr.reset_session("qa-role", cic=True)
    assert _wait(lambda: not mgr.status("qa-role")["alive"])
    assert mgr._role("qa-role").cic_pending is True

    _deliver(mgr, conn, fake, log, run["id"], "second")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    modes = [line.split()[0] for line in log.read_text().splitlines()]
    sids = [line.split()[1] for line in log.read_text().splitlines()]
    assert modes == ["new", "new"]
    assert sids[0] != sids[1]
    assert sid1 == sids[0]


def test_restart_process_preserves_session(env):
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    sid1 = mgr.status("qa-role")["session_id"]

    mgr.restart_process("qa-role")
    assert _wait(lambda: not mgr.status("qa-role")["alive"])

    _deliver(mgr, conn, fake, log, run["id"], "second")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    modes = [line.split()[0] for line in log.read_text().splitlines()]
    sids = [line.split()[1] for line in log.read_text().splitlines()]
    assert modes == ["new", "resume"]
    assert sids == [sid1, sid1]


@pytest.mark.parametrize("action", ["restart", "reset"])
def test_planned_kill_marks_switching_during_kill(env, monkeypatch, action):
    """计划内重启/重置的杀人窗口必须让 scheduler.monitor 看到 switching，不能误判失败。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first",
             extra_env={"FAKE_TURN_DELAY": "2"})
    assert _wait(lambda: mgr.status("qa-role")["status"] == "busy")

    started = threading.Event()
    release = threading.Event()
    original = mgr._kill_locked

    def blocking_kill(r, graceful=True):
        started.set()
        assert release.wait(5)
        return original(r, graceful=graceful)

    monkeypatch.setattr(mgr, "_kill_locked", blocking_kill)
    target = mgr.restart_process if action == "restart" else mgr.reset_session
    worker = threading.Thread(target=target, args=("qa-role",))
    worker.start()
    try:
        assert started.wait(5)
        assert mgr.status("qa-role")["switching"] is True
    finally:
        release.set()
        worker.join(15)
    assert not worker.is_alive()


@pytest.mark.parametrize(
    "force, run_status",
    [(True, None), (False, "completed")],
    ids=["running-force", "completed-no-force"],
)
def test_delete_task_kills_persistent_role_process(env, monkeypatch,
                                                   force, run_status):
    """删除任务必须终止常驻角色进程（native_session_id=rs:<role>）。"""
    conn, mgr, fake, log = env
    from anvil.services import daemon as daemon_service
    from anvil.services import tasks as tasks_service

    monkeypatch.setattr(daemon_service, "get_manager", lambda: mgr)
    task = tasks_service.create(conn, title="delete me")
    run = runs_service.create_run(conn, "qa-role", task_id=task["id"])
    runs_service.mark_spawned(conn, run["id"], "rs:qa-role")
    _deliver(mgr, conn, fake, log, run["id"], "work", task_id=task["id"])
    assert _wait(lambda: mgr.status("qa-role")["alive"])
    # 一轮结束后进程空闲；删除任务也应立即释放它。
    assert _wait(lambda: mgr.status("qa-role")["status"] == "idle")
    if run_status is not None:
        runs_service.set_status(conn, run["id"], run_status)

    tasks_service.delete(conn, task["id"], force=force)

    assert tasks_service.get(conn, task["id"]) is None
    assert _wait(lambda: not mgr.status("qa-role")["alive"])


def test_cancel_task_keeps_persistent_role_process(env):
    """cancel 可 reopen，故不杀常驻进程；reopen 后仍复用同一会话。"""
    conn, mgr, fake, log = env
    from anvil.services import tasks as tasks_service

    task = tasks_service.create(conn, title="cancel me")
    run = runs_service.create_run(conn, "qa-role", task_id=task["id"])
    runs_service.mark_spawned(conn, run["id"], "rs:qa-role")
    _deliver(mgr, conn, fake, log, run["id"], "work", task_id=task["id"])
    assert _wait(lambda: mgr.status("qa-role")["status"] == "idle")
    pid = mgr.status("qa-role")["pid"]
    sid = mgr.status("qa-role")["session_id"]

    tasks_service.cancel(conn, task["id"])

    assert tasks_service.get(conn, task["id"])["status"] == "closed"
    st = mgr.status("qa-role")
    assert st["alive"] and st["pid"] == pid

    tasks_service.reopen(conn, task["id"])
    assert tasks_service.get(conn, task["id"])["status"] == "todo"
    _deliver(mgr, conn, fake, log, run["id"], "again", task_id=task["id"])
    assert _wait(lambda: mgr.status("qa-role")["status"] == "idle")
    st = mgr.status("qa-role")
    assert st["alive"] and st["pid"] == pid and st["session_id"] == sid


FAIL_RUNTIME = '''
import json, os, sys
mode = "resume" if "--resume" in sys.argv else "new"
sid = sys.argv[sys.argv.index("--resume" if mode == "resume" else "--session-id") + 1]
with open(os.environ["FAKE_ARGV_LOG"], "a") as f:
    f.write(mode + " " + sid + "\\n")
print(json.dumps({"type": "system", "subtype": "init", "session_id": sid}), flush=True)
for line in sys.stdin:
    sys.exit(2)
'''


def test_spawn_uses_binary_utf8_pipes(env, monkeypatch):
    """stdin 用 UTF-8 字节帧（LF），stdout 走二进制管道由 reader 统一解码。"""
    conn, mgr, fake, log = env
    captured: dict = {}

    class FakeProc:
        pid = 12345
        stdin = None
        stdout = io.BytesIO(b"")

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    def fake_popen(args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr("anvil.services.daemon.subprocess.Popen", fake_popen)
    r = mgr._role("qa-role")
    mgr._spawn(conn, r, _SpawnSpec(
        executable=sys.executable,
        args_new=["--version"], args_resume=["--version"],
        ctx={}, cwd=str(fake.parent), env={},
    ))

    assert "text" not in captured or captured["text"] is False
    assert "encoding" not in captured
    assert captured["stdin"] == subprocess.PIPE
    assert captured["stdout"] == subprocess.PIPE
    frame = frame_user_message("中文").encode("utf-8")
    assert frame.endswith(b"\n") and b"\r\n" not in frame


def test_reader_crash_is_logged_and_process_terminated(env):
    """reader 解码/管道异常不能静默死掉；要记录 traceback 并终止子进程。"""
    conn, mgr, fake, log = env

    class BrokenStdout:
        def __iter__(self):
            return self

        def __next__(self):
            raise UnicodeDecodeError("gbk", b"\x80", 0, 1, "invalid start byte")

    class BrokenProc:
        pid = 1
        stdin = None
        stdout = BrokenStdout()

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    r = mgr._role("qa-role")
    r.proc = BrokenProc()
    r.session_id = "sid"
    r.token = "tok"
    mgr._reader_loop(r)

    log_path = config.AGENTS_DIR / "qa-role" / "logs" / "role-session.log"
    text = log_path.read_text(encoding="utf-8")
    assert "reader crashed" in text
    assert "UnicodeDecodeError" in text


def test_failure_clears_session_for_next_wake(env, monkeypatch):
    conn, mgr, fake, log = env
    monkeypatch.setattr(config, "RESET_SESSION_ON_FAILURE", True)
    fail = fake.parent / "fail_runtime.py"
    fail.write_text(FAIL_RUNTIME, encoding="utf-8")

    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver_script(mgr, conn, fail, log, run["id"], "boom")
    assert _wait(lambda: not mgr.status("qa-role")["alive"])
    assert _wait(lambda: _session_row(mgr.db_path)["session_id"] == "")

    _deliver(mgr, conn, fake, log, run["id"], "retry")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    modes = [line.split()[0] for line in log.read_text().splitlines()]
    assert modes == ["new", "new"]


# ---- 多任务上下文槽 ---------------------------------------------------------

def _role_log(run_id, conn):
    row = runs_service.get_run(conn, run_id)
    return open(row["log_path"], encoding="utf-8").read()


def _argv_lines(log):
    return [line.split() for line in log.read_text().splitlines() if line.strip()]


def test_task_switch_uses_separate_session_per_task(env):
    """A/B 两个任务各自新建会话；再回 A/B 时分别 resume 自己的 session。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    assert mgr.status("qa-role")["context_task_id"] == ta["id"]

    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    assert mgr.status("qa-role")["context_task_id"] == tb["id"]

    lines = _argv_lines(log)
    assert [x[0] for x in lines] == ["new", "new"]
    sid_a, sid_b = lines[0][1], lines[1][1]
    assert sid_a != sid_b

    _deliver(mgr, conn, fake, log, ra["id"], "A2", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    assert _argv_lines(log)[2] == ["resume", sid_a]

    _deliver(mgr, conn, fake, log, rb["id"], "B2", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    assert _argv_lines(log)[3] == ["resume", sid_b]

    c = open_conn(mgr.db_path)
    try:
        rows = {
            r["task_key"]: r["session_id"]
            for r in c.execute(
                "SELECT task_key, session_id FROM role_task_sessions "
                "WHERE role_slug='qa-role'").fetchall()
        }
    finally:
        c.close()
    assert rows[ta["id"]] == sid_a
    assert rows[tb["id"]] == sid_b


def test_slice_switch_uses_separate_session_per_slice(env):
    """同一 task 的 A/B 切片各自新建会话；来回切换分别 resume 自己的 session。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task T")
    ra = runs_service.create_run(conn, "qa-role", task["id"], slice_key="A")
    rb = runs_service.create_run(conn, "qa-role", task["id"], slice_key="B")

    _deliver(mgr, conn, fake, log, ra["id"], "A1",
             task_id=task["id"], slice_key="A")
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    st = mgr.status("qa-role")
    assert st["context_task_id"] == task["id"]
    assert st["context_slice_key"] == "A"

    _deliver(mgr, conn, fake, log, rb["id"], "B1",
             task_id=task["id"], slice_key="B")
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    assert mgr.status("qa-role")["context_slice_key"] == "B"

    lines = _argv_lines(log)
    assert [x[0] for x in lines] == ["new", "new"]
    sid_a, sid_b = lines[0][1], lines[1][1]
    assert sid_a != sid_b

    _deliver(mgr, conn, fake, log, ra["id"], "A2",
             task_id=task["id"], slice_key="A")
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    assert _argv_lines(log)[2] == ["resume", sid_a]

    _deliver(mgr, conn, fake, log, rb["id"], "B2",
             task_id=task["id"], slice_key="B")
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    assert _argv_lines(log)[3] == ["resume", sid_b]

    c = open_conn(mgr.db_path)
    try:
        rows = {
            r["task_key"]: (r["task_id"], r["slice_key"], r["session_id"])
            for r in c.execute(
                "SELECT task_key, task_id, slice_key, session_id "
                "FROM role_task_sessions WHERE role_slug='qa-role'").fetchall()
        }
    finally:
        c.close()
    assert rows[f"{task['id']}::slice::A"] == (task["id"], "A", sid_a)
    assert rows[f"{task['id']}::slice::B"] == (task["id"], "B", sid_b)


def test_reset_session_only_clears_target_slice(env):
    """slice 级 reset 只清目标切片；当前在另一个切片时进程不受影响。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task T")
    ra = runs_service.create_run(conn, "qa-role", task["id"], slice_key="A")
    rb = runs_service.create_run(conn, "qa-role", task["id"], slice_key="B")

    _deliver(mgr, conn, fake, log, ra["id"], "A1",
             task_id=task["id"], slice_key="A")
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, rb["id"], "B1",
             task_id=task["id"], slice_key="B")
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    sid_a, sid_b = [x[1] for x in _argv_lines(log)[:2]]

    mgr.reset_session("qa-role", task_id=task["id"], cycle_key="A")
    st = mgr.status("qa-role")
    assert st["alive"] is True
    assert st["context_slice_key"] == "B"
    c = open_conn(mgr.db_path)
    try:
        row = c.execute(
            "SELECT session_id FROM role_task_sessions "
            "WHERE role_slug='qa-role' AND task_key=?",
            (f"{task['id']}::slice::A",)).fetchone()
    finally:
        c.close()
    assert row is None

    # 回到 A 时必须新开会话；B 仍能 resume。
    _deliver(mgr, conn, fake, log, ra["id"], "A2",
             task_id=task["id"], slice_key="A")
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    assert _argv_lines(log)[2][0] == "new"
    assert _argv_lines(log)[2][1] != sid_a
    _deliver(mgr, conn, fake, log, rb["id"], "B2",
             task_id=task["id"], slice_key="B")
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    assert _argv_lines(log)[3] == ["resume", sid_b]


def test_busy_role_queues_other_task_until_turn_end(env):
    """角色忙 A 时 B 的消息排队；A 的 turn 结束后才切换上下文处理 B。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"],
             extra_env={"FAKE_TURN_DELAY": "1.0"})
    assert _wait(lambda: mgr.status("qa-role")["status"] == "busy", timeout=2)
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    st = mgr.status("qa-role")
    assert st["context_task_id"] == ta["id"]
    assert st["queue_len"] == 1
    assert st["queue"][0]["task_id"] == tb["id"]

    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended", timeout=6)
    assert mgr.status("qa-role")["context_task_id"] == tb["id"]
    assert [x[0] for x in _argv_lines(log)] == ["new", "new"]


def test_queued_message_resumes_after_process_exits(env):
    """进程在 turn 中退出时，剩余队列不能被丢在内存里；退出后应自动续投下一条。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task A")
    ra = runs_service.create_run(conn, "qa-role", task["id"])
    rb = runs_service.create_run(conn, "qa-role", task["id"])
    exit_once = fake.parent / "exit-once.marker"

    # Hold the first process until A2 is queued, even on slow CI runners.
    release = fake.parent / "allow-exit.marker"
    try:
        _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=task["id"],
                 extra_env={"FAKE_EXIT_RELEASE_FILE": str(release),
                            "FAKE_EXIT_ONCE_FILE": str(exit_once)})
        assert _wait(lambda: mgr.status("qa-role")["status"] == "busy", timeout=2)
        _deliver(mgr, conn, fake, log, rb["id"], "A2", task_id=task["id"])
        assert mgr.status("qa-role")["queue_len"] == 1
    finally:
        release.touch()

    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended",
                 timeout=10), "退出后遗留队列应被重新投递并完成"
    assert exit_once.exists()
    st = mgr.status("qa-role")
    assert st["queue_len"] == 0
    assert st["context_task_id"] == task["id"]


def test_reset_session_only_clears_target_task(env):
    """run/任务级 reset 只清该任务槽；角色在别的任务上的上下文保持可恢复。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    sid_a, sid_b = [x[1] for x in _argv_lines(log)[:2]]

    # 当前加载 B；清 A 不应杀进程，也不应影响 B。
    mgr.reset_session("qa-role", task_id=ta["id"])
    assert mgr.status("qa-role")["alive"] is True
    assert mgr.status("qa-role")["context_task_id"] == tb["id"]

    c = open_conn(mgr.db_path)
    try:
        keys = {r["task_key"] for r in c.execute(
            "SELECT task_key FROM role_task_sessions WHERE role_slug='qa-role'").fetchall()}
    finally:
        c.close()
    assert ta["id"] not in keys and tb["id"] in keys

    _deliver(mgr, conn, fake, log, ra["id"], "A2", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    latest_a = [x for x in _argv_lines(log) if x[1] != sid_b][-1]
    assert latest_a[0] == "new"  # A 的旧上下文已清，不能 resume

    _deliver(mgr, conn, fake, log, rb["id"], "B2", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    assert _argv_lines(log)[-1] == ["resume", sid_b]


def test_idle_release_keeps_each_task_session_resumable(env):
    """空闲释放进程后，A/B 仍能各自 resume 自己的会话。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    sid_a, sid_b = [x[1] for x in _argv_lines(log)[:2]]

    mgr.kill("qa-role")
    assert _wait(lambda: not mgr.status("qa-role")["alive"])

    _deliver(mgr, conn, fake, log, ra["id"], "A2", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    assert _argv_lines(log)[-1] == ["resume", sid_a]

    _deliver(mgr, conn, fake, log, rb["id"], "B2", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    assert _argv_lines(log)[-1] == ["resume", sid_b]


def test_first_entry_to_task_builds_cic_with_task_history(env):
    """首次进入某任务：新会话前缀包含该任务的消息（CIC），而不是 A 的上下文。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    tasks_service.comment(conn, tb["id"], "human", "SPECIAL-B-CONTEXT")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    body = _role_log(rb["id"], conn)
    assert "SPECIAL-B-CONTEXT" in body
    assert "当前任务 ID：" + tb["id"] in body


def test_resume_task_injects_delta_since_last_visit(env):
    """回到任务 A 时恢复会话，并补上离开期间的新评论。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")

    tasks_service.comment(conn, ta["id"], "human", "AFTER-LEAVING-A")
    _deliver(mgr, conn, fake, log, ra["id"], "A2", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    body = _role_log(ra["id"], conn)
    assert "你离开任务期间的新进展" in body
    assert "AFTER-LEAVING-A" in body


def test_cancel_active_task_continues_with_queued_other_task(env):
    """删除正忙任务 A：不能把已删槽又写回，且队列里的 B 应继续处理。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"],
             extra_env={"FAKE_TURN_DELAY": "1.0"})
    assert _wait(lambda: mgr.status("qa-role")["status"] == "busy", timeout=2)
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])

    assert mgr.cancel_task("qa-role", ta["id"]) is True
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended", timeout=6)
    st = mgr.status("qa-role")
    assert st["context_task_id"] == tb["id"]

    c = open_conn(mgr.db_path)
    try:
        keys = {r["task_key"] for r in c.execute(
            "SELECT task_key FROM role_task_sessions WHERE role_slug='qa-role'").fetchall()}
    finally:
        c.close()
    assert ta["id"] not in keys  # 已删除任务不能被切回时重新写回
    assert tb["id"] in keys


def test_reminder_run_releases_temp_process(env):
    """知识管理提醒临时拉起的进程：本轮结束立即回收，run 标为 completed。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None, prompt="daily review")
    conn.execute(
        "INSERT INTO reminder_wakes (run_id, role_slug, was_alive, created_at) "
        "VALUES (?,?,?,?)",
        (run["id"], "qa-role", 0, "2026-10-24T09:00:00+08:00"),
    )
    conn.commit()
    _deliver(mgr, conn, fake, log, run["id"], "daily review")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "completed")
    assert _wait(lambda: mgr.status("qa-role")["alive"] is False)
    assert mgr.status("qa-role")["current_run_id"] is None
    check = open_conn(mgr.db_path)
    try:
        left = check.execute(
            "SELECT COUNT(*) FROM reminder_wakes WHERE run_id=?", (run["id"],)
        ).fetchone()[0]
    finally:
        check.close()
    assert left == 0


def test_reminder_run_keeps_already_running_process(env):
    """触发前已在干活的角色：提醒结束不杀进程，继续原来的工作。"""
    conn, mgr, fake, log = env
    warm = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, warm["id"], "warm")
    assert _wait(lambda: _run_status(mgr.db_path, warm["id"]) == "suspended")
    assert mgr.status("qa-role")["alive"] is True

    run = runs_service.create_run(conn, "qa-role", task_id=None, prompt="daily review")
    conn.execute(
        "INSERT INTO reminder_wakes (run_id, role_slug, was_alive, created_at) "
        "VALUES (?,?,?,?)",
        (run["id"], "qa-role", 1, "2026-10-24T09:00:00+08:00"),
    )
    conn.commit()
    _deliver(mgr, conn, fake, log, run["id"], "daily review")
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "completed")
    assert mgr.status("qa-role")["alive"] is True


def test_exit_callback_carries_only_current_run(env):
    """进程退出只上报实际执行的 run；排队 run 不被连带判失败。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task A")
    ra = runs_service.create_run(conn, "qa-role", task["id"])
    rb = runs_service.create_run(conn, "qa-role", task["id"])
    exit_once = fake.parent / "callback-exit-once.marker"
    seen: list[tuple[str, int, str | None]] = []
    mgr.on_exit = lambda role, code, run_id: seen.append((role, code, run_id))

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=task["id"],
             extra_env={"FAKE_EXIT_ONCE_FILE": str(exit_once),
                        "FAKE_EXIT_AFTER": "0.5"})
    _deliver(mgr, conn, fake, log, rb["id"], "A2", task_id=task["id"])
    assert mgr.status("qa-role")["queue_len"] == 1

    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended", timeout=10)
    assert seen == [("qa-role", 0, ra["id"])]
    assert _run_status(mgr.db_path, rb["id"]) == "suspended"


def test_tool_eperm_exit_callback_carries_runtime_env_error(env):
    """工具级 EPERM 启动失败：reader 立即终止进程并上报 runtime_env_error。"""
    conn, mgr, fake, log = env
    seen: list[tuple] = []
    mgr.on_exit = lambda role, code, run_id, failure_class=None, failure_message=None: (
        seen.append((role, code, run_id, failure_class, failure_message)))
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "first", extra_env={
        "FAKE_TOOL_ERROR": (
            "EPERM: operation not permitted, mkdir '/private/tmp/claude-501/x'"),
    })
    assert _wait(lambda: seen, timeout=10), "EPERM 应触发 on_exit"
    role, _code, run_id, failure_class, failure_message = seen[0]
    assert role == "qa-role" and run_id == run["id"]
    assert failure_class == "runtime_env_error"
    assert "EPERM" in failure_message
    # 进程被终止且上下文按失败处理（不 --resume 坏会话）。
    assert _wait(lambda: not mgr.status("qa-role")["alive"], timeout=5)


def test_terminal_queued_run_is_not_delivered(env, monkeypatch):
    """排队期间 run 已 failed/abandoned：flush 必须丢弃，不能把角色设为 busy。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task A")
    ra = runs_service.create_run(conn, "qa-role", task["id"])
    rb = runs_service.create_run(conn, "qa-role", task["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=task["id"],
             extra_env={"FAKE_TURN_DELAY": "1.0"})
    assert _wait(lambda: mgr.status("qa-role")["status"] == "busy", timeout=2)
    # Capture the previously intermittent status read during the drop audit.
    during_drop = []
    drop = mgr._queue_drop

    def capture(*args):
        during_drop.append(mgr.status("qa-role"))
        return drop(*args)

    monkeypatch.setattr(mgr, "_queue_drop", capture)
    _deliver(mgr, conn, fake, log, rb["id"], "SHOULD-NOT-RUN", task_id=task["id"])
    runs_service.set_status(conn, rb["id"], "failed", ended_at=time.strftime(
        "%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), failure_class="test")

    assert _wait(lambda: mgr.status("qa-role")["queue_len"] == 0, timeout=8)
    st = mgr.status("qa-role")
    assert st["current_run_id"] is None
    assert len(during_drop) == 1
    assert during_drop[0]["current_run_id"] is None
    assert during_drop[0]["queue_len"] == 1
    assert _run_status(mgr.db_path, rb["id"]) == "failed"
    body = _role_log(rb["id"], conn)
    assert "SHOULD-NOT-RUN" not in body
    check = open_conn(mgr.db_path)
    try:
        dropped = check.execute(
            "SELECT COUNT(*) FROM audit WHERE action='queue.dropped' AND task_id=?",
            (task["id"],)).fetchone()[0]
    finally:
        check.close()
    assert dropped >= 1


def test_task_reset_preserves_other_task_queue(env):
    """task 级 reset 只丢该 task 队列；另一个 task 的排队消息继续执行。"""
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])

    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"],
             extra_env={"FAKE_TURN_DELAY": "1.0"})
    assert _wait(lambda: mgr.status("qa-role")["status"] == "busy", timeout=2)
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    assert mgr.status("qa-role")["queue_len"] == 1

    mgr.reset_session("qa-role", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended", timeout=8)
    assert _run_status(mgr.db_path, rb["id"]) == "suspended"


def test_reader_exit_clears_current_fields_and_db(env):
    """进程退出后内存和 DB 的 current_* 都不能残留。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task A")
    run = runs_service.create_run(conn, "qa-role", task["id"])
    exit_once = fake.parent / "clear-current.marker"
    _deliver(mgr, conn, fake, log, run["id"], "A1", task_id=task["id"],
             extra_env={"FAKE_EXIT_ONCE_FILE": str(exit_once)})
    assert _wait(lambda: mgr.status("qa-role")["alive"] is False, timeout=8)
    st = mgr.status("qa-role")
    assert st["current_task_id"] is None
    assert st["current_run_id"] is None
    check = open_conn(mgr.db_path)
    try:
        row = check.execute(
            "SELECT current_task_id, current_run_id, current_step_id, busy_since "
            "FROM role_sessions WHERE role_slug='qa-role'").fetchone()
    finally:
        check.close()
    assert row is not None
    assert all(row[k] is None for k in (
        "current_task_id", "current_run_id", "current_step_id", "busy_since"))


def test_task_level_reset_does_not_clear_slice_slot(env):
    """task 级 run 的 session reset 只清 task 级槽，同 task 的 slice 槽必须保留。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="Task T")
    task_run = runs_service.create_run(conn, "qa-role", task["id"])
    slice_run = runs_service.create_run(conn, "qa-role", task["id"], slice_key="A")

    _deliver(mgr, conn, fake, log, task_run["id"], "task-level",
             task_id=task["id"])
    assert _wait(lambda: _run_status(mgr.db_path, task_run["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, slice_run["id"], "slice-level",
             task_id=task["id"], slice_key="A")
    assert _wait(lambda: _run_status(mgr.db_path, slice_run["id"]) == "suspended")

    mgr.reset_session("qa-role", task_id=task["id"])
    c = open_conn(mgr.db_path)
    try:
        rows = {r["task_key"] for r in c.execute(
            "SELECT task_key FROM role_task_sessions WHERE role_slug='qa-role'"
        ).fetchall()}
    finally:
        c.close()
    assert task["id"] not in rows
    assert f"{task['id']}::slice::A" in rows


def test_context_switch_marks_old_running_run_suspended(env, monkeypatch):
    """切走旧上下文时旧 run 必须落 suspended，否则 resolver 会永久等 running 结束。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    runs_service.set_status(conn, run["id"], "running")

    class AliveProc:
        def poll(self):
            return None

    r = mgr._role("qa-role")
    r.current_run_id = run["id"]
    r.context_key = None
    r.proc = AliveProc()
    monkeypatch.setattr(mgr, "_kill_locked", lambda *a, **k: None)
    monkeypatch.setattr(mgr, "_slot_load", lambda *a, **k: None)
    monkeypatch.setattr(mgr, "_spawn", lambda *a, **k: None)
    monkeypatch.setattr(mgr, "_send_locked", lambda *a, **k: True)
    monkeypatch.setattr(mgr, "_project_before_delivery", lambda *a, **k: None)
    item = _Queued(
        text="x", run_id=run["id"], task_id=None,
        spec=_SpawnSpec(executable=sys.executable, args_new=[], args_resume=[],
                        ctx={}, cwd=str(fake.parent), env={}),
        slice_key=None, priority=100,
    )

    assert mgr._switch_context_inner(conn, r, item, "__global__") is True
    assert _run_status(mgr.db_path, run["id"]) == "suspended"
    # 正常上下文切换不是后端重启：不能用 system_restart 抹黑恢复队列/UI。
    conn2 = open_conn(mgr.db_path)
    try:
        row = runs_service.get_run(conn2, run["id"])
    finally:
        conn2.close()
    assert row["suspend_kind"] == runs_service.SUSPEND_IDLE


def test_delivery_refresh_drops_committed_unread_block(tmp_path):
    """排队期间角色已 inbox commit：投递前重算未读，去掉过期“## 未读会话”。"""
    from types import SimpleNamespace
    from anvil.util import now_iso
    from anvil.services import agent_inbox

    conn = connect(str(tmp_path / "refresh.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    tasks_service.mention(conn, "T1", "pm", "dev", "请复核接口")
    aid = conn.execute("SELECT MAX(id) AS n FROM activities").fetchone()["n"]
    agent_inbox.commit(conn, "dev", "T1", aid)

    text = ("## 步骤续跑\n继续 S1\n\n"
            "<!-- ANVIL:UNREAD_START -->\n"
            "## 未读会话（1 条，最近 3 条）\n- [pm] 请复核接口\n\n"
            "处理完执行 commit。\n"
            "<!-- ANVIL:UNREAD_END -->\n\n"
            "## 完成方式\nanvil step submit ...\n\n## 协作与挑战\nXXX")
    item = _Queued(text=text, run_id=None, task_id="T1", spec=None)
    out = DaemonManager._refresh_unread_block(
        conn, SimpleNamespace(role="dev"), item, text)
    assert "## 未读会话" not in out
    assert "请复核接口" not in out
    assert "## 步骤续跑" in out and "## 协作与挑战" in out
    # 关键：不能把未读块之后的 STEP_PROTOCOL 核心（完成方式/submit 指令）截掉。
    assert "## 完成方式" in out and "anvil step submit" in out
    conn.close()


def test_delivery_refresh_leaves_legacy_text_without_markers_unchanged(tmp_path):
    """没有精确边界标记的旧文本不能被宽松探测截断。"""
    from types import SimpleNamespace

    conn = connect(str(tmp_path / "legacy.db"))
    text = "## 未读会话（1 条）\n- [pm] x\n\n## 完成方式\nanvil step submit ..."
    item = _Queued(text=text, run_id=None, task_id=None, spec=None)
    out = DaemonManager._refresh_unread_block(
        conn, SimpleNamespace(role="dev"), item, text)
    assert out == text
    conn.close()


def test_step_wake_is_stale_when_step_not_running_or_rebound(tmp_path):
    """步骤已推进/重绑后，排队中的旧 step 唤醒必须丢弃。"""
    from anvil.services import workflow as wf_service
    from anvil.util import now_iso

    conn = connect(str(tmp_path / "stale.db"))
    now = now_iso()
    conn.execute("INSERT INTO tasks (id,title,status,created_at,updated_at) "
                 "VALUES ('T1','t','in_progress',?,?)", (now, now))
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {"steps": [
        {"id": "S1", "title": "x", "role": "dev"}]})
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,started_at) "
        "VALUES ('R1','dev','T1','suspended',?,'S1',?)", (wf["id"], now))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1' "
        "WHERE workflow_id=? AND step_id='S1'", (wf["id"],))
    conn.commit()
    assert runs_service.session_target(conn, "R1")["stale_step"] is False

    conn.execute("UPDATE workflow_steps SET status='approved' WHERE workflow_id=?",
                 (wf["id"],))
    conn.commit()
    assert runs_service.session_target(conn, "R1")["stale_step"] is True

    conn.execute("UPDATE workflow_steps SET status='running', run_id='R2' "
                 "WHERE workflow_id=?", (wf["id"],))
    conn.commit()
    assert runs_service.session_target(conn, "R1")["stale_step"] is True
    conn.close()


def test_delivery_without_on_render_clears_wake_note(env):
    """无重渲染回调时快照视为权威：写 stdin 成功后照常消费 wake_note。"""
    conn, mgr, fake, log = env
    task = tasks_service.create(conn, title="t")
    run = runs_service.create_run(conn, "qa-role", task_id=task["id"])
    conn.execute("UPDATE runs SET wake_note='[一次性] note' WHERE id=?",
                 (run["id"],))
    conn.commit()

    _deliver(mgr, conn, fake, log, run["id"], "work", task_id=task["id"])
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    row = conn.execute("SELECT wake_note FROM runs WHERE id=?",
                       (run["id"],)).fetchone()
    assert row["wake_note"] is None


def test_delivery_consumes_wake_note_without_legacy_render_fallback(env):
    """Canonical Context Packet consumes wake_note once; on_render is legacy."""
    conn, mgr, fake, log = env
    mgr.on_render = lambda run_id: (_ for _ in ()).throw(RuntimeError("boom"))
    task = tasks_service.create(conn, title="t")
    run = runs_service.create_run(conn, "qa-role", task_id=task["id"])
    note = "[一次性] note"
    conn.execute("UPDATE runs SET wake_note=? WHERE id=?", (note, run["id"]))
    conn.commit()

    _deliver(mgr, conn, fake, log, run["id"],
             f"## 回到原切片上下文\n{note}\n\nwork", task_id=task["id"])
    assert _wait(lambda: _run_status(mgr.db_path, run["id"]) == "suspended")
    row = conn.execute("SELECT wake_note FROM runs WHERE id=?",
                       (run["id"],)).fetchone()
    assert row["wake_note"] is None
    assert note in _role_log(run["id"], conn)
    kinds = [r["kind"] for r in conn.execute(
        "SELECT kind FROM context_manifests ORDER BY id").fetchall()]
    assert kinds == ["context_packet"]


def test_agent_env_strips_human_auth(monkeypatch):
    """Agent 子进程只能拿到运行级 ANVIL_TOKEN，不能继承 human token。"""
    from anvil.services import daemon as daemon_service

    monkeypatch.setenv("ANVIL_AUTH_TOKEN", "human-secret")
    monkeypatch.setenv("ANVIL_TOKEN", "inherited-run-token")
    monkeypatch.setenv("ANVIL_TEST_AUTH", "1")
    env = daemon_service._clean_env({
        "ANVIL_TOKEN": "run-token",
        "ANVIL_AUTH_TOKEN": "runtime-human-secret",
        "FOO": "bar",
    })
    assert env["ANVIL_TOKEN"] == "run-token"
    assert env["FOO"] == "bar"
    assert "ANVIL_AUTH_TOKEN" not in env
    assert "ANVIL_TEST_AUTH" not in env


def test_spawn_records_sandbox_instance(env):
    """M0：持久进程 spawn 必须落一条 sandbox_instances，并回填到 run。"""
    conn, mgr, fake, log = env
    run = runs_service.create_run(conn, "qa-role", task_id=None)
    _deliver(mgr, conn, fake, log, run["id"], "hello")

    def has_instance():
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM sandbox_instances").fetchone()
        return int(row["n"] or 0) >= 1

    assert _wait(has_instance)
    row = conn.execute(
        "SELECT * FROM sandbox_instances ORDER BY created_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    assert row["role_slug"] == "qa-role"
    assert row["backend"] in ("host", "windows_job")
    assert row["status"] in ("starting", "running", "exited")
    run_row = conn.execute(
        "SELECT sandbox_instance_id FROM runs WHERE id=?", (run["id"],)).fetchone()
    assert run_row["sandbox_instance_id"] == row["id"]


# ---- bounded context handoff (recovery Phase 4) ---------------------------


def _two_task_handoff_env(env):
    conn, mgr, fake, log = env
    ta = tasks_service.create(conn, title="Task A")
    tb = tasks_service.create(conn, title="Task B")
    ra = runs_service.create_run(conn, "qa-role", ta["id"])
    rb = runs_service.create_run(conn, "qa-role", tb["id"])
    _deliver(mgr, conn, fake, log, ra["id"], "A1", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    _deliver(mgr, conn, fake, log, rb["id"], "B1", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    return conn, mgr, fake, log, ta, tb, ra, rb


def _new_log_tail(conn, run_id, before: str) -> str:
    body = _role_log(run_id, conn)
    return body[len(before):] if body.startswith(before) else body


def _handoff_section(text: str) -> str:
    start = text.find("## 你离开任务期间的新进展")
    if start < 0:
        return ""
    end = text.find("当前任务 ID：", start)
    if end < 0:
        end = len(text)
    return text[start:end].strip()


def test_resume_handoff_takes_newest_and_drains_older_next_resume(env):
    conn, mgr, fake, log, ta, tb, ra, rb = _two_task_handoff_env(env)
    for i in range(1, 46):
        tasks_service.comment(conn, ta["id"], "human", f"EVENTMARK-{i:02d} 进展")

    before = _role_log(ra["id"], conn)
    _deliver(mgr, conn, fake, log, ra["id"], "A2", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    body = _new_log_tail(conn, ra["id"], before)
    assert "## 你离开任务期间的新进展" in body
    assert "EVENTMARK-45" in body and "EVENTMARK-36" in body
    assert "EVENTMARK-35" not in body and "EVENTMARK-01" not in body
    assert "另有 35 条更早进展" in body

    # 第二次恢复：上一次未渲染的更早事件必须继续送达，且不重复已送出的最新事件。
    _deliver(mgr, conn, fake, log, rb["id"], "B2", task_id=tb["id"])
    assert _wait(lambda: _run_status(mgr.db_path, rb["id"]) == "suspended")
    before2 = _role_log(ra["id"], conn)
    _deliver(mgr, conn, fake, log, ra["id"], "A3", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    body2 = _new_log_tail(conn, ra["id"], before2)
    assert "EVENTMARK-35" in body2 and "EVENTMARK-26" in body2
    assert "EVENTMARK-45" not in body2 and "EVENTMARK-25" not in body2
    assert "另有 25 条更早进展" in body2
    run_row = runs_service.get_run(conn, ra["id"])
    assert run_row["failure_class"] != "context_rotation_loop"


def test_resume_handoff_enforces_char_budget(env, monkeypatch):
    conn, mgr, fake, log, ta, tb, ra, rb = _two_task_handoff_env(env)
    monkeypatch.setattr(config, "CONTEXT_HANDOFF_MAX_CHARS", 260)
    monkeypatch.setattr(config, "CONTEXT_HANDOFF_MAX_ITEMS", 10)
    tasks_service.comment(conn, ta["id"], "human", "LONGBODY " + "Z" * 800)
    tasks_service.comment(conn, ta["id"], "human", "SECOND " + "Y" * 800)

    before = _role_log(ra["id"], conn)
    _deliver(mgr, conn, fake, log, ra["id"], "A2", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    body = _new_log_tail(conn, ra["id"], before)
    section = _handoff_section(body)
    assert section, body[-1000:]
    assert len(section) <= 260
    assert "SECOND" in section
    assert "另有 1 条更早进展" in section
    assert "Y" * 400 not in section


def test_resume_handoff_reaches_warm_context_packet(env):
    conn, mgr, fake, log, ta, tb, ra, rb = _two_task_handoff_env(env)
    # 常驻会话 resume 的 warm packet 路径要求 run 有 native session 标记。
    conn.execute(
        "UPDATE runs SET native_session_id='rs:qa-role' WHERE id IN (?, ?)",
        (ra["id"], rb["id"]))
    conn.commit()
    tasks_service.comment(conn, ta["id"], "human", "WARMPACKETHANDOFF")
    before = _role_log(ra["id"], conn)
    _deliver(mgr, conn, fake, log, ra["id"], "A2", task_id=ta["id"])
    assert _wait(lambda: _run_status(mgr.db_path, ra["id"]) == "suspended")
    body = _new_log_tail(conn, ra["id"], before)
    assert "WARMPACKETHANDOFF" in body
    # Canonical warm packet: delta state + handoff, no legacy prefix duplication.
    assert "## 任务状态（增量）" in body
    # 同一份 handoff 只出现一次。
    assert body.count("## 你离开任务期间的新进展") == 1
