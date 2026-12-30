"""Daemon 共享类型与上下文工具（进程模型/用量/CIC 基础件）。"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import SimpleQueue
from typing import TYPE_CHECKING

from .. import config
from ..db import open_conn
from ..sandbox.env import HOST_SESSION_ENV, host_session_keys
from ..util import (decode_child_output, force_utf8_stdio, jdumps, jloads, now_iso,
                    scrub_agent_env)
from . import context_budget, context_window_policy, ledger
from .background_wait import BackgroundWait, TurnOutput

if TYPE_CHECKING:
    from .delivery_writer import FrameWrite

# 兼容旧导入（daemon.py 仍按这个名字导入）；实际清洗以 host_session_keys 为准，
# 以便同时覆盖 ANVIL_SANDBOX_STRIP_ENV 与 CODEX_SANDBOX*。
_SESSION_ENV_KEYS = frozenset(HOST_SESSION_ENV)


_MODEL_VARIANT_SUFFIX = re.compile(r"\[(?:1m|200k|128k)\]$", re.IGNORECASE)


logger = logging.getLogger("anvil.daemon")


class _DeliveryError(RuntimeError):
    """投递失败（spawn/stdin）；由队列循环记录并继续下一条。"""


def _clean_env(extra: dict[str, str]) -> dict[str, str]:
    # 继承环境里不能带人类认证；extra 只允许注入角色自己的运行级 ANVIL_TOKEN。
    strip = host_session_keys(os.environ)
    base = {k: v for k, v in os.environ.items() if k not in strip}
    merged = scrub_agent_env(base, allow_run_token=False)
    merged.update(scrub_agent_env(extra, allow_run_token=True))
    # Windows 默认按系统 ANSI/OEM 代码页输出；强制 Python 子进程使用 UTF-8，
    # 避免角色/tool 输出的中文在 stdout 日志里变成乱码。必须覆盖继承值：
    # 父环境或 runtime env 里的 PYTHONIOENCODING=gbk 会让 setdefault 失效。
    return force_utf8_stdio(merged)


_CONTEXT_OVERFLOW_MARKERS = (
    "prompt is too long",
    "context limit reached",
    "context window exceeded",
    "exceeds the context window",
    "reached its context window limit",
    "context_length_exceeded",
    "input length and max_tokens exceed",
)


def _is_context_overflow(text: str) -> bool:
    """识别各 CLI/API 形态的上下文超限错误（大小写不敏感）。"""
    low = (text or "").lower()
    return any(marker in low for marker in _CONTEXT_OVERFLOW_MARKERS)


_RESUME_UNAVAILABLE_MARKERS = (
    "no conversation found with session id",
    "no conversation found with session",
    "session not found",
    "session does not exist",
    "could not find session",
    "invalid session id",
)


def _is_resume_unavailable(text: str) -> bool:
    """CLI 报告 ``--resume`` 的目标会话在磁盘上已不存在。

    只在本次 spawn 确实使用了 ``--resume`` 时调用；新会话的正常输出里也可能
    出现类似字样（例如角色正在排查本问题），不能无条件判失败。
    """
    low = (text or "").lower()
    return any(marker in low for marker in _RESUME_UNAVAILABLE_MARKERS)


_PAYLOAD_OVERFLOW_MARKERS = (
    "request too large",
    "max 32mb",
    "accumulated images and attachments",
    "pushed the request over the limit",
    "remove older images",
    "payload too large",
    "request_too_large",
)


def _is_payload_overflow(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in _PAYLOAD_OVERFLOW_MARKERS)


def _attachment_chars(ev: dict) -> int:
    """估算事件中图片/附件的 base64 字符数（用于请求体大小保护）。"""
    def block_chars(block) -> int:
        if not isinstance(block, dict):
            return 0
        kind = block.get("type")
        if kind == "image":
            return len(str((block.get("source") or {}).get("data") or ""))
        if kind == "tool_result":
            content = block.get("content")
            if isinstance(content, list):
                return sum(block_chars(x) for x in content)
            return 0
        if kind in ("attachment", "file"):
            return len(str(block.get("data") or block.get("content") or ""))
        return 0

    message = ev.get("message")
    if not isinstance(message, dict):
        return 0
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(block_chars(b) for b in content)


_USAGE_CAMEL = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_input_tokens": "cacheReadInputTokens",
    "cache_creation_input_tokens": "cacheCreationInputTokens",
}


def _aggregate_model_usage(models: dict) -> dict:
    agg = {}
    for snake, camel in _USAGE_CAMEL.items():
        agg[snake] = sum(
            int((v or {}).get(camel) or 0)
            for v in models.values() if isinstance(v, dict))
    return agg


def extract_usage(ev: dict) -> dict:
    """从 result 事件提取 usage；兼容 modelUsage（camelCase）聚合。"""
    usage = ev.get("usage")
    if isinstance(usage, dict) and usage:
        return usage
    mu = ev.get("modelUsage")
    if isinstance(mu, dict):
        agg = _aggregate_model_usage(mu)
        if any(agg.values()):
            return agg
    return {}


def extract_turn_usage(ev: dict) -> dict:
    """取「本轮」token 用量。

    Claude Code 的 assistant 事件 usage.output_tokens 恒为 0，且同一轮多个
    assistant 事件会重复携带完整 input；只有 result 事件带真实输出量。
    优先用 model_usage_since_last_result（明确标注为 since last result），
    再退回 result.usage / modelUsage。
    """
    since = ev.get("model_usage_since_last_result")
    if isinstance(since, dict):
        agg = _aggregate_model_usage(since)
        if any(agg.values()):
            return agg
    usage = ev.get("usage")
    if isinstance(usage, dict) and usage:
        return usage
    return extract_usage(ev)


def frame_user_message(text: str) -> str:
    """stream-json 输入帧（claude --input-format stream-json）。"""
    return json.dumps(
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}},
        ensure_ascii=False,
    ) + "\n"


# 槽格式由 ContextPolicy 统一定义；旧键逐字节保持不变。
GLOBAL_TASK_KEY = context_window_policy.GLOBAL_TASK_KEY
RSI_REFLECT_TASK_KEY = "__rsi_reflect__"


CONTEXT_SEP = context_window_policy.CONTEXT_SEP
# 可选 stage 维度：追加在 task/slice 之后，例如 T1::slice::A::stage::verify。
# 旧键没有该后缀，解析与输出保持完全一致。
CONTEXT_STAGE_SEP = context_window_policy.CONTEXT_STAGE_SEP


_ALL_SLOTS = object()


def context_key(task_id: str | None, slice_key: str | None = None,
                origin: str | None = None, stage: str | None = None,
                slice_id: str | None = None) -> str:
    """上下文槽 key：task 级 / slice 级 / __global__ / RSI 反思独立槽。

    ``slice_id`` 是 per-slice 上下文的 identity（``workflow_steps.step_id``）。
    传入时优先用它作为 key 的 slice 段；不传时退回旧的 ``slice_key``（cycle 级），
    因此旧调用逐字节兼容。stage 是可选维度，用于同一 (task, slice) 下按阶段
    隔离会话槽。
    """
    if origin == "rsi_reflect":
        return RSI_REFLECT_TASK_KEY
    if not task_id:
        # #364: a staged no-task slot is its own address
        # (__global__::stage::<stage>); without a stage the legacy global key
        # stays byte-identical.
        return context_window_policy.global_slot(stage=stage)
    component = str(slice_id or "").strip() or slice_key
    key = f"{task_id}{CONTEXT_SEP}{component}" if component else str(task_id)
    stage_text = str(stage or "").strip()
    return f"{key}{CONTEXT_STAGE_SEP}{stage_text}" if stage_text else key


def context_parts_full(
        key: str | None) -> tuple[str | None, str | None, str | None]:
    """Parse a context key into (task_id, slice_key, stage).

    旧键没有 stage 后缀，stage 恒为 None；task/slice 结果与 ``context_parts``
    完全一致。
    """
    if key in (None, GLOBAL_TASK_KEY):
        return (None, None, None)
    text = str(key)
    stage = None
    if CONTEXT_STAGE_SEP in text:
        text, stage = text.split(CONTEXT_STAGE_SEP, 1)
        stage = stage or None
    if text == GLOBAL_TASK_KEY:
        # #364: __global__::stage::<stage> is still a taskless slot.
        return (None, None, stage)
    if CONTEXT_SEP in text:
        task_id, slice_key = text.split(CONTEXT_SEP, 1)
        return (task_id or None, slice_key or None, stage)
    return (text, None, stage)


def context_parts(key: str | None) -> tuple[str | None, str | None]:
    """Parse a context key into (task_id, slice_key); stage 维度被忽略。"""
    task_id, slice_key, _stage = context_parts_full(key)
    return (task_id, slice_key)


def task_key(task_id: str | None) -> str:
    """兼容旧调用：task 级上下文 key。"""
    return context_key(task_id)


def task_id_of(key: str | None) -> str | None:
    return context_parts(key)[0]


def slice_key_of(key: str | None) -> str | None:
    return context_parts(key)[1]


def stage_of(key: str | None) -> str | None:
    """上下文 key 的 stage 维度；旧键返回 None。"""
    return context_parts_full(key)[2]


def rebase_role_session_after_stall(
    conn: sqlite3.Connection,
    role_slug: str,
    *,
    busy_since: str | None,
    updated_at: str | None,
) -> bool:
    """Discount scheduler/host suspension from a busy role clock.

    Canonical ``role_sessions`` writer helper for the scheduler stall rebase;
    never called from the API adapter layer.
    """
    cur = conn.execute(
        "UPDATE role_sessions SET busy_since=?, updated_at=? "
        "WHERE role_slug=?",
        (busy_since, updated_at, role_slug))
    return cur.rowcount == 1


def clear_session(conn, role: str, note: str = "session reset",
                  task_key_value=_ALL_SLOTS, all_slices: bool = False,
                  task_id: str | None = None, slice_id: str | None = None,
                  stage: str | None = None, *, commit: bool = True) -> None:
    """清空角色会话槽；下一次唤醒新建会话（不 --resume）。

    task_key_value 默认清空该角色的**所有任务槽**；传入具体 key 时只清对应
    context（task 级 key 只清 task 级槽；slice key 只清该 slice）。
    `all_slices=True` 才把 task id 展开成该 task 的全部 slice 槽（任务删除用）。

    传入 ``stage``（连同 ``task_id``）时按 ``(role, task, slice_id, stage)`` 列
    删除，而不是精确匹配 opaque key：同一决定槽即使历史 key 形态不同（slice 段
    用 cycle 或 step_id）也会被清掉。不传 stage 时保持原有精确 key 行为。
    role_sessions 是当前活跃进程的镜像，只有清到当前槽（或全部）时才清空镜像。
    """
    stage_scoped = (stage is not None and task_id is not None
                    and not all_slices)
    # v1.8x #210 shadow: mirror explicit slot clears; old table is authoritative.
    from ..db.v18x_context import shadow_context_clear
    if task_key_value is _ALL_SLOTS:
        shadow_context_clear(conn, role_slug=role, all_slots=True)
    elif all_slices and task_id:
        shadow_context_clear(conn, role_slug=role, task_id=task_id, all_slices=True)
    elif task_id is not None:
        shadow_context_clear(
            conn, role_slug=role, task_id=task_id, slice_id=slice_id,
            stage=stage)
    if task_key_value is _ALL_SLOTS:
        conn.execute("DELETE FROM role_task_sessions WHERE role_slug=?", (role,))
        conn.execute(
            "UPDATE role_sessions SET session_id='', status='dead', pid=NULL, "
            "last_context_tokens=NULL, current_task_id=NULL, current_run_id=NULL, "
            "current_step_id=NULL, current_context_key=NULL, current_slice_key=NULL, current_stage=NULL, "
            "last_error=?, updated_at=? WHERE role_slug=?",
            (note, now_iso(), role),
        )
    else:
        key = str(task_key_value)
        exact_slice = CONTEXT_SEP in key and key != GLOBAL_TASK_KEY
        parsed_task_id = context_parts(key)[0]
        if stage_scoped:
            # 按 (task, slice_id, stage) 列删除：即使 key 形态与持久化时不符也命中。
            conn.execute(
                "DELETE FROM role_task_sessions WHERE role_slug=? AND task_id=? "
                "AND slice_id IS ? AND stage IS ?",
                (role, task_id, slice_id, stage),
            )
        elif exact_slice:
            conn.execute(
                "DELETE FROM role_task_sessions WHERE role_slug=? AND task_key=?",
                (role, key),
            )
        elif key == GLOBAL_TASK_KEY:
            conn.execute(
                "DELETE FROM role_task_sessions WHERE role_slug=? AND task_key=?",
                (role, key),
            )
        elif all_slices:
            # 任务删除：展开为该 task 的全部 slice 槽。
            conn.execute(
                "DELETE FROM role_task_sessions WHERE role_slug=? "
                "AND (task_id=? OR task_key=?)",
                (role, parsed_task_id, parsed_task_id),
            )
        else:
            # 精确 task 级 key：只清 task 级槽，不误伤同 task 的 slice 槽。
            conn.execute(
                "DELETE FROM role_task_sessions WHERE role_slug=? AND task_key=?",
                (role, key),
            )
        row = conn.execute(
            "SELECT current_context_key, current_task_id FROM role_sessions WHERE role_slug=?",
            (role,),
        ).fetchone()
        active_key = row["current_context_key"] if row else None
        if not active_key and row:
            active_key = context_key(row["current_task_id"])
        active_task = task_id_of(active_key)
        if stage_scoped:
            # 活动槽是否就是被清的 (task, slice_id, stage) 槽；比较解析后的维度，
            # 不依赖 opaque key 的精确字符串。
            clear_active = (
                active_key is not None
                and active_task == task_id
                and stage_of(active_key) == stage
                and (slice_id is None or slice_key_of(active_key) == slice_id))
        elif all_slices and not exact_slice and key != GLOBAL_TASK_KEY:
            clear_active = active_task == parsed_task_id
        else:
            clear_active = active_key == key
        if clear_active:
            conn.execute(
                "UPDATE role_sessions SET session_id='', last_context_tokens=NULL, "
                "current_task_id=NULL, current_run_id=NULL, current_step_id=NULL, "
                "current_context_key=NULL, current_slice_key=NULL, current_stage=NULL, "
                "last_error=?, updated_at=? WHERE role_slug=?",
                (note, now_iso(), role),
            )
        else:
            conn.execute(
                "UPDATE role_sessions SET last_error=?, updated_at=? WHERE role_slug=?",
                (note, now_iso(), role),
            )
    if commit:
        conn.commit()


@dataclass
class _SpawnSpec:
    """拉起/恢复一个角色进程所需的参数；随队列消息保存，跨任务切换时使用。"""
    executable: str
    args_new: list[str]
    args_resume: list[str]
    ctx: dict
    cwd: str
    env: dict
    model_pool: list[str] = field(default_factory=list)
    context_window_floor: int | None = None
    runtime_id: str | None = None
    workspace_path: str | None = None
    timeout_seconds: float | None = None
    # v1.60 沙箱策略快照；digest 变化时在同一上下文槽内重建进程。
    sandbox_policy: dict = field(default_factory=dict)
    sandbox_policy_digest: str | None = None


@dataclass
class _Queued:
    """一条待投递消息；task_id + slice_key + stage 决定文本属于哪个上下文槽。

    Persistent queued runs keep only lightweight metadata here (``lazy=True``,
    empty ``text`` and ``spec=None``); prompt rendering, pinned snapshot
    materialization and spawn-spec resolution happen when the role actually
    delivers the item.
    """
    text: str = ""
    run_id: str | None = None
    task_id: str | None = None
    spec: _SpawnSpec | None = None
    slice_key: str | None = None        # cycle key（inbox/时间线/决策作用域）
    slice_id: str | None = None         # per-slice 上下文 identity（step_id）
    stage: str | None = None
    priority: int = 100
    # 入队时刻：队列按等待时长老化，避免高优先级消息永久压住普通步骤。
    enqueued_at: float = field(default_factory=time.time)
    # 入队时 run.wake_note 的快照；写 stdin 成功后按它做 CAS 清除，
    # 避免把渲染后追加的新 note 一并清掉。
    wake_note: str | None = None
    # 本次唤醒的上下文去重缓存（投递队列按次创建；投影与上下文包共享）。
    wake_memo: object | None = None
    # 投递被丢弃时的结构化原因（stale_step_wake / run_became_non_dispatchable）。
    drop_reason: str | None = None
    # #444: persisted queue row / delivery-time resolution markers.
    persistent: bool = False
    lazy: bool = False
    resolved: bool = False
    rendered_wake_note: str | None = None
    # 当前持久化投递尝试序号（claim_delivering 返回值），用于失败重试记录。
    delivery_attempt: int = 0
    # #487: unified durable work-queue claim (token/fence/lease).
    delivery_claim: object | None = None
    claim_token: str | None = None
    fence: int = 0
    claim_lease_expires_at: str | None = None


def clear_slice_sessions(conn, role: str, task_id: str,
                         note: str = "workflow restarted") -> None:
    """只清该 task 的 slice 槽，保留 task 级上下文槽。

    新一次 workflow execution 的 slice_key 可能复用旧 key；不清旧槽就会
    --resume 上一次执行的对话。task 级上下文（规划/讨论）不在清理范围。
    """
    conn.execute(
        "DELETE FROM role_task_sessions WHERE role_slug=? AND task_id=? "
        "AND (slice_key IS NOT NULL OR task_key LIKE ?)",
        (role, task_id, f"%{CONTEXT_SEP}%"),
    )
    from ..db.v18x_context import shadow_context_clear
    shadow_context_clear(
        conn, role_slug=role, task_id=task_id, slices_only=True)
    row = conn.execute(
        "SELECT current_task_id, current_context_key, current_slice_key "
        "FROM role_sessions WHERE role_slug=?", (role,)).fetchone()
    if row is not None and row["current_task_id"] == task_id and (
            row["current_slice_key"]
            or CONTEXT_SEP in str(row["current_context_key"] or "")):
        conn.execute(
            "UPDATE role_sessions SET session_id='', last_context_tokens=NULL, "
            "current_task_id=NULL, current_run_id=NULL, current_step_id=NULL, "
            "current_context_key=NULL, current_slice_key=NULL, current_stage=NULL, "
            "last_error=?, updated_at=? WHERE role_slug=?",
            (note, now_iso(), role))
    conn.commit()


@dataclass
class _Role:
    role: str
    proc: subprocess.Popen | None = None
    session_id: str | None = None
    # 新建会话在 CLI 回传 system init 之前只是候选 id；不能先写进槽，
    # 否则 CLI 启动即退出时会留下一个磁盘上从不存在的 session 供下次 --resume。
    session_provisional: bool = False
    # 本次进程是否用 `--resume <session>` 拉起；resume 丢失检测只看这类进程。
    spawned_with_resume: bool = False
    # reader 捕获到的 resume-unavailable 原文；退出时作为 failure_class 上报。
    resume_unavailable: str | None = None
    token: str | None = None
    model_id: str | None = None
    served_model_id: str | None = None
    model_pool: list[str] = field(default_factory=list)
    context_window_floor: int | None = None
    # R2 (#387/#395): the per-run override is owned by ContextBudget; the
    # cache is keyed by run id, so a new run re-reads the step override.
    context_budget_cache: context_budget.RunOverrideCache = field(
        default_factory=context_budget.RunOverrideCache)
    busy: bool = False
    busy_since: float | None = None
    last_active: float = 0.0
    queue: list[_Queued] = field(default_factory=list)
    # #445: persisted run rows beyond DELIVERY_QUEUE_MAX_DEPTH stay queued in
    # run_deliveries (authoritative); this marks an active backpressure episode.
    queue_overflow: bool = False
    queue_backpressure_logged: bool = False
    current_run_id: str | None = None
    current_task_id: str | None = None
    current_step_id: str | None = None
    last_task_id: str | None = None
    last_slice_key: str | None = None   # cycle key
    last_slice_id: str | None = None    # per-slice context identity (step_id)
    last_step_id: str | None = None
    # 当前加载槽所属的 cycle / slice（step_id）；上下文 key 的 slice 段是
    # per-slice identity，时间线/inbox/知识按 cycle_key 过滤。
    current_slice_key: str | None = None
    current_slice_id: str | None = None
    # 当前进程加载的上下文槽（task_key 或 __global__）；None = 尚未加载。
    context_key: str | None = None
    # v1.86.1: one task workspace has one writer. The active turn holds this
    # lease; the next role's spawn waits (bounded) until it is released.
    workspace_lease_id: str | None = None
    workspace_lease_task: str | None = None
    loaded_spec: _SpawnSpec | None = None
    # 正在执行计划内上下文切换（杀旧进程 → 拉新进程）；调度器/看门狗据此跳过。
    switching: bool = False
    # 该槽上次投递时已见过的任务活动 id，用于恢复时生成增量交接。
    slot_seen_activity: int = 0
    handoff_pending: str = ""
    # 本次恢复 handoff 实际选中（待接受后标记为已表示）的活动 id。
    handoff_selected_ids: list[int] = field(default_factory=list)
    # 已交付但尚未并入连续 watermark 的活动 id 区间 [[start, end], ...]。
    handoff_seen_intervals: list[list[int]] = field(default_factory=list)
    context_tokens: int = 0
    # 当前会话累计的图片/附件 base64 字符数（约等于请求体大小）。
    payload_chars: int = 0
    # API 报错后自适应收紧的窗口（只调小不调大）；用于修正模型名推断不准的情况。
    adaptive_window: int | None = None
    cic_pending: bool = False
    # 最近一次已完成投影的 run；同一 run 的重复投递不重复投影。
    last_projected_run_id: str | None = None
    context_overflow: bool = False
    context_overflow_reason: str | None = None
    # 触发溢出的进程；旧 reader 输掉进程竞态时不能被后来者消费。
    context_overflow_proc: subprocess.Popen | None = None
    # 工具级启动失败（EPERM/ENOENT/sandbox deny）：run 判 runtime_env_error，不 suspend。
    runtime_env_error: str | None = None
    runtime_env_error_run: str | None = None
    # 进程世代：每次 spawn +1，用于防止旧 reader 回写新进程状态。
    proc_generation: int = 0
    pending_write: FrameWrite | None = None
    retiring_write: FrameWrite | None = None
    # v1.60 沙箱实例（与当前进程一对一；kill/退出后清空）。
    sandbox_instance_id: str | None = None
    sandbox_backend: str | None = None
    sandbox_policy_digest: str | None = None
    suppress_exit: bool = False
    current_log_path: str | None = None
    # 当前 run 中运行时原生 subagent（Task/Agent）的观测状态；不是 Anvil 任务。
    active_subagents: dict[str, dict] = field(default_factory=dict)
    turn_output: TurnOutput = field(default_factory=TurnOutput)
    background_wait: BackgroundWait = field(default_factory=BackgroundWait)
    pending_context_resets: SimpleQueue = field(default_factory=SimpleQueue)
    # #454 进程内存观测与计划内回收计数（仅 manager 存活期间保留；审计落库）。
    rss_bytes: int = 0
    rss_mib: float = 0.0
    rss_peak_bytes: int = 0
    rss_pid: int | None = None
    rss_sampled_at: float = 0.0
    consecutive_turns: int = 0
    total_turns: int = 0
    recycle_count: int = 0
    last_recycle_reason: str | None = None
    last_recycle_at: str | None = None
    last_recycle_turns: int | None = None
    last_recycle_rss_bytes: int | None = None
    log_lock: threading.Lock = field(default_factory=threading.Lock)
    lock: threading.Lock = field(default_factory=threading.Lock)
    reader: threading.Thread | None = None
    stop: bool = False

    def writer_blocked(self) -> bool:
        old = self.retiring_write
        return bool(old and (not old.drained.is_set() or old.proc.poll() is None))
