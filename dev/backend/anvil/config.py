"""Anvil backend configuration.

Values come from environment variables with sensible defaults. Data directories
(agents/repos/runtimes) are kept separate from the source tree per design —
"files are the source of truth, SQLite holds state".
"""
from __future__ import annotations

import json
import os
import platform as _platform
import sys
from pathlib import Path

from . import config_registry as _registry

# Source tree root: .../dev (backend/cli/frontend live here).
ROOT_DIR = Path(__file__).resolve().parents[2]


def _frontend_dist() -> Path:
    # 打包后前端静态随 PyInstaller 数据目录分发；dev 时用源码树 build 产物。
    if getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS) / "frontend"
    return ROOT_DIR / "frontend" / "dist"


FRONTEND_DIST = _frontend_dist()


def _default_log_dir() -> Path:
    """源码：<项目根>/log；打包：<anvil-server.exe 所在目录>/log。"""
    if getattr(sys, "_MEIPASS", None) or getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "log"
    return ROOT_DIR.parent / "log"


ACTIVE_PROFILE = _registry.active_profile()
PROFILE = ACTIVE_PROFILE


def _env(name: str, default: str) -> str:
    """Read an env override, else the active profile override, else ``default``."""
    if name in os.environ:
        return os.environ[name]
    override = _registry.profile_override(ACTIVE_PROFILE, name)
    if override is not None:
        return override
    return default


def validate_config(environ=None) -> str:
    """Validate the process environment against the typed config registry."""
    return _registry.validate_env(environ)


# Runtime data root. Defaults to <aliceAgent>/data (sibling of dev/ and design.md).
DATA_DIR = Path(_env("ANVIL_DATA_DIR", str(ROOT_DIR.parent / "data"))).expanduser()

SQLITE_PATH = Path(_env("ANVIL_SQLITE_PATH", str(DATA_DIR / "anvil.db"))).expanduser()
# 运行日志：默认项目根 log/，Windows 源码模式即 <项目根>\log\anvil.log。
LOG_DIR = Path(_env("ANVIL_LOG_DIR", str(_default_log_dir()))).expanduser()
LOG_LEVEL = _env("ANVIL_LOG_LEVEL", "INFO").upper()
LOG_MAX_BYTES = int(_env("ANVIL_LOG_MAX_BYTES", str(20 * 1024 * 1024)))
LOG_BACKUPS = int(_env("ANVIL_LOG_BACKUPS", "10"))
AGENTS_DIR = Path(_env("ANVIL_AGENTS_DIR", str(DATA_DIR / "agents"))).expanduser()
REPOS_DIR = Path(_env("ANVIL_REPOS_DIR", str(DATA_DIR / "repos"))).expanduser()
# 任务数据存储（与知识库完全分开）。task_workspaces 表 + 每任务目录。
TASK_WORKSPACES_DIR = Path(
    _env("ANVIL_TASK_WORKSPACES_DIR", str(DATA_DIR / "task-workspaces"))).expanduser()


def task_workspaces_root() -> Path:
    """任务工作空间根目录：显式 env 优先，否则从当前 DATA_DIR 派生。

    测试会 monkeypatch ``config.DATA_DIR``，所以调用时读取，而不是复用导入期
    冻结的模块级常量。环境变量名与解析只在这里出现一处。
    """
    env = _env("ANVIL_TASK_WORKSPACES_DIR", "")
    if env:
        return Path(env).expanduser()
    return Path(DATA_DIR) / "task-workspaces"


def onboarding_enabled() -> bool:
    """``ANVIL_ONBOARDING=0`` 关闭 onboarding；调用时读取，便于运行时/测试切换。"""
    return _env("ANVIL_ONBOARDING", "1") != "0"


def test_auth_enabled() -> bool:
    """``ANVIL_TEST_AUTH=1`` 开启测试鉴权旁路；调用时读取。"""
    return _env("ANVIL_TEST_AUTH", "0") == "1"


# P2-3 内存边界：per-run 锁表与 daemon 角色表的上限。锁表按引用计数淘汰，
# 角色表只淘汰已死亡且空闲的条目；超出上限时保留正在执行的条目。
ORCHESTRATOR_MAX_RUN_LOCKS = int(
    _env("ANVIL_ORCHESTRATOR_MAX_RUN_LOCKS", "2048"))
DAEMON_ROLE_TABLE_MAX = int(
    _env("ANVIL_DAEMON_ROLE_TABLE_MAX", "256"))

# 主题知识库（跨任务）与 Channel 知识库的文件根目录。
KNOWLEDGE_REPOS_DIR = Path(
    _env("ANVIL_KNOWLEDGE_REPOS_DIR", str(DATA_DIR / "knowledge-repos"))).expanduser()
CHANNELS_DIR = Path(_env("ANVIL_CHANNELS_DIR", str(DATA_DIR / "channels"))).expanduser()
# v1.50：隐藏回放集 / 运行时提案 / 导入隔离目录。
ROLE_EVAL_DIR = Path(_env("ANVIL_ROLE_EVAL_DIR", str(DATA_DIR / "eval"))).expanduser()
RUNTIME_PROPOSALS_DIR = Path(
    _env("ANVIL_RUNTIME_PROPOSALS_DIR", str(DATA_DIR / "runtime-proposals"))).expanduser()
ROLE_IMPORTS_DIR = Path(
    _env("ANVIL_ROLE_IMPORTS_DIR", str(DATA_DIR / "imports"))).expanduser()

# LangGraph 检查点独立文件（与 anvil.db 隔离，见 graph/__init__.py）。
GRAPH_DB_PATH = Path(_env("ANVIL_GRAPH_DB_PATH", str(DATA_DIR / "anvil-graph.db"))).expanduser()

# 后台调度器间隔（秒，design §6.1「每 5 秒扫描」）。
SCHEDULER_INTERVAL = float(_env("ANVIL_SCHEDULER_INTERVAL", "5.0"))
# #478: 调度内核 plan→commit 模式。
# plan = 只读计划后在单事务提交（v1.88.0 默认，影子比对差异归零后切换）；
# shadow = 旧调度实际执行 + 只读新计划比对并审计差异（灰度观测）；
# legacy = 回退到旧内联调度（回滚开关）。
SCHEDULER_DISPATCH_MODE = _env(
    "ANVIL_SCHEDULER_DISPATCH_MODE", "plan").strip().lower()
if SCHEDULER_DISPATCH_MODE not in ("plan", "shadow", "legacy"):
    raise RuntimeError(
        "ANVIL_SCHEDULER_DISPATCH_MODE must be 'plan', 'shadow' or 'legacy'")
# 布尔回滚开关：置 0 时即使 mode=plan 也回退旧调度。
SCHEDULER_PLAN_COMMIT_ENABLED = _env(
    "ANVIL_SCHEDULER_PLAN_COMMIT", "1") != "0"
# SSE 事件驱动（v1.70 P1-4 / #156）：每订阅有界队列；tick 仅在状态变化时发布，
# 空闲时按该间隔兜底发布一次，兼容仍在按 tick 刷新的客户端。
SSE_QUEUE_MAX_SIZE = int(_env("ANVIL_SSE_QUEUE_MAX", "256"))
SSE_TICK_FALLBACK_SECONDS = float(_env("ANVIL_SSE_TICK_FALLBACK", "30"))
# v1.70 M0 可观测性：单个调度 phase 超过该毫秒数时写 warning；0 关闭告警。
SCHEDULER_PHASE_WARN_MS = float(
    _env("ANVIL_SCHEDULER_PHASE_WARN_MS", "500"))
# #451: 总 tick 超过该毫秒数时写 warning；0 关闭告警（总耗时仍记录在 last_tick_ms）。
SCHEDULER_TICK_WARN_MS = float(
    _env("ANVIL_SCHEDULER_TICK_WARN_MS", "0"))

# #491 observability/SLO thresholds; evaluated in slo_metrics.snapshot() alerts.
SLO_SCHEDULER_PHASE_P95_MS = float(
    _env("ANVIL_SLO_SCHEDULER_PHASE_P95_MS", "500"))
SLO_SCHEDULER_PHASE_FAILURES_MAX = int(
    _env("ANVIL_SLO_SCHEDULER_PHASE_FAILURES_MAX", "0"))
SLO_SCHEDULER_TICK_P95_MS = float(
    _env("ANVIL_SLO_SCHEDULER_TICK_P95_MS", "5000"))
SLO_RECOVERY_SUCCESS_RATE_MIN = float(
    _env("ANVIL_SLO_RECOVERY_SUCCESS_RATE_MIN", "0.5"))
SLO_RECOVERY_MTTR_SECONDS_MAX = float(
    _env("ANVIL_SLO_RECOVERY_MTTR_SECONDS_MAX", "1800"))
SLO_LEASE_FENCE_VIOLATIONS_MAX = int(
    _env("ANVIL_SLO_LEASE_FENCE_VIOLATIONS_MAX", "0"))
SLO_HUMAN_WAIT_MAX_HOURS = float(
    _env("ANVIL_SLO_HUMAN_WAIT_MAX_HOURS", "24"))
SLO_CONTEXT_PACKET_P95_MS = float(
    _env("ANVIL_SLO_CONTEXT_PACKET_P95_MS", "500"))
SLO_CONTEXT_PACKET_MAX_TOKENS = int(
    _env("ANVIL_SLO_CONTEXT_PACKET_MAX_TOKENS", "32000"))
SLO_QUEUE_MAX_DEPTH = int(_env("ANVIL_SLO_QUEUE_MAX_DEPTH", "100"))
SLO_QUEUE_MAX_WAIT_SECONDS = float(
    _env("ANVIL_SLO_QUEUE_MAX_WAIT_SECONDS", "300"))
SLO_FRONTEND_ERROR_RATE_MAX = float(
    _env("ANVIL_SLO_FRONTEND_ERROR_RATE_MAX", "0.05"))
SLO_FRONTEND_P95_MS = float(_env("ANVIL_SLO_FRONTEND_P95_MS", "1000"))
# 低频治理/对账 phase 的节奏（秒）；monitor 与 created-run pump 不受限，仍每 tick 运行。
SCHEDULER_SLOW_PHASE_INTERVAL = float(
    _env("ANVIL_SCHEDULER_SLOW_PHASE_INTERVAL", "15.0"))
# 慢 SQL 诊断开关（dev-only，默认关闭）：> 0 时记录超过该毫秒数的语句。
SLOW_SQL_MS = float(_env("ANVIL_SLOW_SQL_MS", "0"))

# v1.70 P1-1 连接级 PRAGMA（#151）。WAL + NORMAL 在崩溃时可能丢最后一个事务，
# 但不损坏数据库；需要更强持久性时设 ANVIL_SQLITE_SYNC=FULL 换回每次 commit fsync。
SQLITE_SYNC = _env("ANVIL_SQLITE_SYNC", "NORMAL").upper()
# #446 内存边界：请求连接走进程级有界连接池（默认 8 条），每条连接的小页缓存
# 与 mmap 默认收紧，避免并发请求把 RSS 放大到 GB 级。负数表示 KiB
# （-2000 ≈ 2 MiB 页缓存）；回滚旧行为可设 ANVIL_SQLITE_CACHE_SIZE=-20000
# 与 ANVIL_SQLITE_MMAP_SIZE=268435456。
SQLITE_CACHE_SIZE = int(_env("ANVIL_SQLITE_CACHE_SIZE", "-2000"))
# 内存映射上限（字节）；0 关闭。只在文件库上设置。
SQLITE_MMAP_SIZE = int(_env("ANVIL_SQLITE_MMAP_SIZE", "0"))
# #446 进程级连接池上限与等待超时；ANVIL_DB_POOL=0 可回滚为逐连接直开。
DB_POOL_ENABLED = _env("ANVIL_DB_POOL", "1") != "0"
# Windows keeps more headroom: role delivery/workers/request bursts overlap
# while process spawn and antivirus file IO are slower; per-connection cache
# stays bounded (~2 MiB), so 16 connections stay well inside the RSS budget.
_DEFAULT_DB_POOL_SIZE = "16" if sys.platform.startswith("win") else "8"
DB_POOL_SIZE = int(_env("ANVIL_DB_POOL_SIZE", _DEFAULT_DB_POOL_SIZE))
DB_POOL_TIMEOUT_SECONDS = float(_env("ANVIL_DB_POOL_TIMEOUT_SECONDS", "2"))

# 运行超时（秒）：monitor 对超过此时长仍 running 的 run 终止并标 failed（防 agent 卡死）。
RUN_TIMEOUT_SECONDS = float(_env("ANVIL_RUN_TIMEOUT", "600"))
# 资源租约：默认与 run 超时对齐；持有者需在到期前续租。
LEASE_TTL_SECONDS = float(_env("ANVIL_LEASE_TTL", str(RUN_TIMEOUT_SECONDS)))
# 任务工作区单写租约：另一个角色的回合占用工作区时，本角色最多等待多久
# 再放弃本次投递（租约本身由各角色进程在回合结束时释放）。
WORKSPACE_LEASE_WAIT_SECONDS = float(
    _env("ANVIL_WORKSPACE_LEASE_WAIT", "600"))

# workflow 生命周期锁：task 级互斥，覆盖 advance/apply/finalize/create 等跨进程写路径。
WORKFLOW_LOCK_TTL_SECONDS = float(
    _env("ANVIL_WORKFLOW_LOCK_TTL", "120"))
# v1.70 P1-6 / #162：生命周期临界区超过该毫秒数时写 warning；0 关闭告警。
WORKFLOW_LOCK_WARN_MS = float(_env("ANVIL_WORKFLOW_LOCK_WARN_MS", "0"))
# v1.70 P1-6 / #162：把只读准备（git/文件系统校验等）移到全局锁外执行。
# 置 0 回到旧的“锁内校验+写”路径，用于回退与前后对比基准。
WORKFLOW_LOCK_PREPARE_OUTSIDE = _env(
    "ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE", "1").strip().lower() not in (
        "0", "false", "no", "off")


def normalize_workflow_lock_scope(raw: str | None) -> str:
    """归一化生命周期锁作用域，非法值确定性回退到默认 ``task``。

    #187：默认切到 per-task；``global`` 保留一个 release 供显式回退。
    只认归一化后恰好等于 ``global`` 的值，其余（未设置、``task``、拼写错误等）
    一律解析为 ``task``，避免配置 typo 在灰度期间静默回退到全局锁。
    """
    scope = (raw or "").strip().lower()
    return "global" if scope == "global" else "task"


# #186/#187：生命周期锁的进程内作用域。task = 按 task_id 分桶，无关任务可并行，
# 跨进程 per-task DB lease 不变（v1.71 默认）；global = 单个进程级锁
# （v1.70 行为，保留一个 release 作为显式回退）。
WORKFLOW_LOCK_SCOPE = normalize_workflow_lock_scope(
    _env("ANVIL_WORKFLOW_LOCK_SCOPE", "task"))
# 修订草案无主/过期清理（小时）；0 表示只清理 base workflow 失效的草案。
REVISION_DRAFT_TTL_HOURS = float(
    _env("ANVIL_REVISION_DRAFT_TTL_HOURS", "168"))
# Utility LLM 调用（AI 生成画像/角色）经默认 CLI 运行时执行；同步请求的超时（秒）。
UTILITY_TIMEOUT_SECONDS = float(_env("ANVIL_UTILITY_TIMEOUT", "120"))
# 一次性辅助调用的思考强度 / 模型 / 单次预算（美元）。保守默认：low effort，
# 不覆盖模型，不设预算（<=0 表示不传 --max-budget-usd）。
UTILITY_EFFORT = _env("ANVIL_UTILITY_EFFORT", "low")
UTILITY_MODEL = _env("ANVIL_UTILITY_MODEL", "")
UTILITY_MAX_BUDGET_USD = float(_env("ANVIL_UTILITY_MAX_BUDGET_USD", "0") or "0")

# 问题板 → 外部问题跟踪服务器。测试只发空 list，给较短超时；正式提交可能批量较大。
# connect 单独限制：DNS/TCP 建连慢时不必耗掉整个读超时，报错也能区分阶段。
ISSUE_TRACKER_TIMEOUT_SECONDS = float(_env("ANVIL_ISSUE_TRACKER_TIMEOUT", "30"))
ISSUE_TRACKER_TEST_TIMEOUT_SECONDS = float(
    _env("ANVIL_ISSUE_TRACKER_TEST_TIMEOUT", "10"))
ISSUE_TRACKER_CONNECT_TIMEOUT_SECONDS = float(
    _env("ANVIL_ISSUE_TRACKER_CONNECT_TIMEOUT", "5"))
# 外部字段（除 description_md）压缩：超过 512 字符时用 LLM 精简；失败则本地截断兜底。
# 对端 DB 的 string 字段上限按 512 处理，留足安全余量。
ISSUE_TRACKER_FIELD_MAX_CHARS = int(
    _env("ANVIL_ISSUE_TRACKER_FIELD_MAX_CHARS", "512"))
ISSUE_TRACKER_COMPACT_TIMEOUT_SECONDS = float(
    _env("ANVIL_ISSUE_TRACKER_COMPACT_TIMEOUT", "60"))

# 常驻角色运行时（persistent daemon）：默认随生产服务启用；测试环境（create_app 未开
# scheduler）不启用，保持 one-shot 假进程路径可测。
PERSISTENT_RUNTIME = _env("ANVIL_PERSISTENT_RUNTIME", "auto")  # auto | 1 | 0
ROLE_IDLE_RELEASE_MINUTES = float(_env("ANVIL_IDLE_RELEASE_MINUTES", "15"))
# 角色进程非零退出后，下一次唤醒是否丢弃旧 session 上下文新建会话。
RESET_SESSION_ON_FAILURE = _env("ANVIL_RESET_SESSION_ON_FAILURE", "1") == "1"
# `--resume` 的目标会话在磁盘上不存在（No conversation found with session ID）：
# 同一 run 清会话 + CIC 后自动重投，超过该次数判 failed/resume_unavailable。
RESUME_FALLBACK_MAX_ATTEMPTS = int(
    _env("ANVIL_RESUME_FALLBACK_MAX_ATTEMPTS", "3"))
# 孤立 suspended/idle 的 clarify run（进程已退出但任务仍 in_progress）自动恢复。
CLARIFY_ORPHAN_RECOVERY_ENABLED = (
    _env("ANVIL_CLARIFY_ORPHAN_RECOVERY", "1") != "0")
# 挂起多久后才视为孤儿；太小会把正常的 turn 间空闲误判为故障。
CLARIFY_ORPHAN_SECONDS = float(
    _env("ANVIL_CLARIFY_ORPHAN_SECONDS", "90"))
ROLE_SESSION_TOKEN_DAYS = int(_env("ANVIL_ROLE_TOKEN_DAYS", "30"))

# ---- v1.60 执行沙箱 ---------------------------------------------------------
# enforce：按平台首选后端（macOS Seatbelt / Windows 命名 Job）；host-unsafe：显式关闭沙箱。
SANDBOX_MODE = _env("ANVIL_SANDBOX", "enforce").strip().lower()
if SANDBOX_MODE not in ("enforce", "host-unsafe"):
    raise RuntimeError("ANVIL_SANDBOX must be 'enforce' or 'host-unsafe'")
SANDBOX_ENABLED = _env("ANVIL_SANDBOX_ENABLED", "1") == "1"
SANDBOX_STANDARD_TIMEOUT = float(_env("ANVIL_SANDBOX_STANDARD_TIMEOUT", "3600"))
SANDBOX_STANDARD_RSS_MIB = int(_env("ANVIL_SANDBOX_STANDARD_RSS_MIB", "4096"))
SANDBOX_STANDARD_PIDS = int(_env("ANVIL_SANDBOX_STANDARD_PIDS", "256"))
SANDBOX_STANDARD_DISK_MIB = int(_env("ANVIL_SANDBOX_STANDARD_DISK_MIB", "20480"))
# 沙箱内 HOME/CLI 配置放在 cwd 下的这个目录；必须从 diff/提交中排除。
SANDBOX_HOME_DIRNAME = ".anvil/home"
SANDBOX_INSTANCES_DIR = DATA_DIR / "sandbox" / "instances"
SANDBOX_JOBS_DIR = DATA_DIR / "sandbox" / "jobs"
SANDBOX_PROBES_DIR = DATA_DIR / "sandbox" / "probes"
SANDBOX_IMAGE = _env("ANVIL_SANDBOX_IMAGE", "anvil-toolchain:1.81.0")
SANDBOX_JOB_POLL_SECONDS = float(_env("ANVIL_SANDBOX_JOB_POLL_SECONDS", "2"))
# 资源 supervisor 采样节奏：每 tick 只采样一次进程表，15–30s 降低空闲 fork/ps 开销。
SANDBOX_SAMPLE_INTERVAL_SECONDS = float(
    _env("ANVIL_SANDBOX_SAMPLE_INTERVAL_SECONDS", "20"))
SANDBOX_WSL_DISTRO = _env("ANVIL_WSL_DISTRO", "").strip() or None
# 追加剥离子 CLI 环境的宿主标记（逗号/空白分隔）；内置 Claude/Codex 清单见
# sandbox/env.py 的 HOST_SESSION_ENV。
SANDBOX_STRIP_ENV = frozenset(
    item for item in _env("ANVIL_SANDBOX_STRIP_ENV", "").replace(",", " ").split()
    if item)
SANDBOX_JOB_RETENTION_DAYS = int(_env("ANVIL_SANDBOX_JOB_RETENTION_DAYS", "180"))
SANDBOX_INSTANCE_RETENTION_DAYS = int(_env("ANVIL_SANDBOX_INSTANCE_RETENTION_DAYS", "7"))

# 角色未显式配置 permission_mode 时的默认值。本地单用户环境用 bypassPermissions；
# --print 模式下没有交互授权通道，default 会让 agent 停在「等待授权」。
DEFAULT_PERMISSION_MODE = _env("ANVIL_DEFAULT_PERMISSION_MODE", "bypassPermissions")

# CIC（Constructed Initial Context）：空闲释放后若会话上下文超过阈值，不再 --resume，
# 而是新建会话并注入 5 块构造上下文（MEMORY 头/最近消息/最近动作/唤醒）。
# 0 = 自动：按模型上下文窗口 × CIC_RESET_RATIO；>0 = 绝对阈值覆盖。
CIC_THRESHOLD_TOKENS = int(_env("ANVIL_CIC_THRESHOLD_TOKENS", "0"))
# 冷唤醒 CIC 首屏字符预算（Raft 借鉴：只注入有限摘要，其余走拉模式）。
CIC_COLD_BUDGET_CHARS = int(_env("ANVIL_CIC_COLD_BUDGET_CHARS", "32000"))
CIC_RESET_RATIO = float(_env("ANVIL_CIC_RESET_RATIO", "0.8"))
# #362：Claude Code 原生 auto-compact。网关 [1m] 别名按 200K 预算处理时，同时
# 告知运行时不要按 1M 撑大会话；窗口下限由 context_window_policy 钳制到 150K。
CLAUDE_AUTO_COMPACT_WINDOW = int(
    _env("ANVIL_CLAUDE_AUTO_COMPACT_WINDOW", "200000"))
CLAUDE_DISABLE_1M_CONTEXT = _env(
    "ANVIL_CLAUDE_DISABLE_1M_CONTEXT", "1") != "0"
# 模型上下文窗口：优先 ANVIL_MODEL_CONTEXT_WINDOWS（JSON: {"model-id": 1000000}），
# 否则按模型名中的 1m/200k/128k 推断，最后退回默认值。
DEFAULT_CONTEXT_WINDOW = int(_env("ANVIL_DEFAULT_CONTEXT_WINDOW", "200000"))
# 全局保守下限：若角色可能路由到更小窗口的模型，用它兜底（0=不设）。
CONTEXT_WINDOW_FLOOR = int(_env("ANVIL_CONTEXT_WINDOW_FLOOR", "0"))
try:
    _model_windows_raw = json.loads(_env("ANVIL_MODEL_CONTEXT_WINDOWS", "{}") or "{}")
except json.JSONDecodeError:
    _model_windows_raw = {}
MODEL_CONTEXT_WINDOWS: dict[str, int] = {}
for _k, _v in _model_windows_raw.items():
    try:
        _n = int(_v)
    except (TypeError, ValueError):
        continue
    if _n > 0:
        MODEL_CONTEXT_WINDOWS[str(_k)] = _n
# 唤醒时向角色提示“上下文将满”的比例；达到该比例时角色可自行决定是否 reset-context。
CONTEXT_HINT_RATIO = float(_env("ANVIL_CONTEXT_HINT_RATIO", "0.5"))
# 单轮工具循环内的硬保护：assistant 实测上下文达到该比例时，Anvil 主动终止本次会话，
# 下次唤醒用 CIC 新会话重投当前 run（0=关闭）。之所以需要它，是因为一次唤醒可以连续
# 跑几百次工具调用（实测 1 小时 714 次），模型/CLI 的自动压缩只在轮次边界生效，
# 期间上下文会一路涨到 API 的“prompt is too long”。
CONTEXT_HARD_RESET_RATIO = float(_env("ANVIL_CONTEXT_HARD_RESET_RATIO", "0.9"))
# 给单次响应预留的 output 额度；API 的上下文上限是 input+max_tokens，
# 只按窗口算会留下正好一个 max_tokens 的溢出空间。
CONTEXT_OUTPUT_RESERVE_TOKENS = int(_env("ANVIL_CONTEXT_OUTPUT_RESERVE", "32000"))
# 单次 API 请求体上限（按图片/附件 base64 字符数累计估算）。图片/附件不计 token，
# 可能先撞上 “request too large (max 32mb)”；超过该值时主动换新会话。
# 0 = 关闭。默认 24MB，给 JSON/文本留 8MB 余量。
PAYLOAD_HARD_RESET_CHARS = int(_env("ANVIL_PAYLOAD_HARD_RESET_CHARS", "24000000"))
# 附件预算提示：达到该字符数时在唤醒提示里提醒角色“不要再携带大图/大文件”，
# 先固化结论、必要时主动 reset-context。默认 8MB（硬阈值的 1/3）。
PAYLOAD_HINT_CHARS = int(_env("ANVIL_PAYLOAD_HINT_CHARS", "8000000"))
# 同一 run 因上下文溢出自动换会话的最大次数；超过则交给步骤自动恢复队列
# （指数退避重排队，不 @human）。主动水位轮换不计入此预算。
CONTEXT_RESET_MAX_RETRIES = int(_env("ANVIL_CONTEXT_RESET_MAX_RETRIES", "3"))
# 连续上下文轮换（主动水位/硬阈值）上限：CIC 本身超过硬阈值时防止无限
# kill→CIC→spawn。正常轮换不计入失败预算，但连续超过该值转技术性失败。
CONTEXT_ROTATION_MAX_CONSECUTIVE = int(
    _env("ANVIL_CONTEXT_ROTATION_MAX_CONSECUTIVE", "5"))
# 常驻进程已死亡但 run 仍卡在 running 的宽限期（秒）后强制转为 suspended，
# 让步骤看门狗可以续跑/判失败，避免永久占用该角色。
RUN_DEAD_GRACE_SECONDS = float(_env("ANVIL_RUN_DEAD_GRACE_SECONDS", "60"))
# run 卡在 projecting 的看门狗：编排器在 project→spawn 之间崩溃时，定期重新投递。
RUN_PHASE_STALL_SECONDS = float(_env("ANVIL_RUN_PHASE_STALL_SECONDS", "60"))

# 数据库日常备份：启动/调度器每天做一次 SQLite 在线备份，保留最近 N 天。
BACKUP_ENABLED = _env("ANVIL_BACKUP", "1") != "0"
BACKUP_KEEP_DAYS = int(_env("ANVIL_BACKUP_KEEP_DAYS", "7"))
# 独立备份线程的检查间隔：每日备份幂等（当天已有文件即跳过），
# 该间隔只决定跨日边界多久内被发现，不阻塞调度。
BACKUP_CHECK_SECONDS = float(_env("ANVIL_BACKUP_CHECK_SECONDS", "3600"))

# 历史保留与孤儿清理（#452）：可配置保留期 + 调度维护 phase。
# 清理事件/审计/租约/检索事件/终态 checkpoints/工作区/run home/角色日志/沙箱/备份。
# #453: unified background jobs (bounded worker pool independent from the
# HTTP request threadpool). Long / external operations submit here.
BACKGROUND_JOB_WORKERS = max(1, int(_env("ANVIL_BACKGROUND_JOB_WORKERS", "2")))
BACKGROUND_JOB_MAX_PENDING = max(1, int(_env("ANVIL_BACKGROUND_JOB_MAX_PENDING", "64")))
BACKGROUND_JOB_TIMEOUT_SECONDS = float(
    _env("ANVIL_BACKGROUND_JOB_TIMEOUT_SECONDS", "120"))
# Short retry backoff so Windows transient file-handle/Defender locks clear.
BACKGROUND_JOB_RETRY_DELAY_SECONDS = max(
    0.0, float(_env("ANVIL_BACKGROUND_JOB_RETRY_DELAY_SECONDS", "1")))
# #487: unified durable work-queue lease/heartbeat TTL (claims for background
# jobs, delivery and wake share the claim token + fence + lease contract).
WORK_QUEUE_LEASE_SECONDS = max(1.0, float(
    _env("ANVIL_WORK_QUEUE_LEASE_SECONDS", "60")))
TASK_DELETE_CLEANUP_MAX_ATTEMPTS = max(
    1, int(_env("ANVIL_TASK_DELETE_CLEANUP_MAX_ATTEMPTS", "3")))

HISTORY_RETENTION_ENABLED = _env("ANVIL_HISTORY_RETENTION", "1") != "0"
HISTORY_RETENTION_INTERVAL_SECONDS = float(
    _env("ANVIL_HISTORY_RETENTION_INTERVAL_SECONDS", "3600"))
HISTORY_EVENT_RETENTION_DAYS = int(
    _env("ANVIL_HISTORY_EVENT_RETENTION_DAYS", "90"))
HISTORY_AUDIT_RETENTION_DAYS = int(
    _env("ANVIL_HISTORY_AUDIT_RETENTION_DAYS", "180"))
HISTORY_LEASE_RETENTION_DAYS = int(
    _env("ANVIL_HISTORY_LEASE_RETENTION_DAYS", "30"))
# 终态 run 的 LangGraph checkpoints/writes 保留天数。
RUN_CHECKPOINT_RETENTION_DAYS = int(
    _env("ANVIL_RUN_CHECKPOINT_RETENTION_DAYS", "30"))
# 角色日志（run-*.log / role-session.log）保留天数。
ROLE_LOG_RETENTION_DAYS = int(
    _env("ANVIL_ROLE_LOG_RETENTION_DAYS", "30"))
# 清理后执行 SQLite 空间整理（VACUUM / incremental_vacuum）与 PRAGMA optimize。
HISTORY_RETENTION_VACUUM_ENABLED = _env(
    "ANVIL_HISTORY_RETENTION_VACUUM", "1") != "0"
HISTORY_RETENTION_ANALYZE_ENABLED = _env(
    "ANVIL_HISTORY_RETENTION_ANALYZE", "1") != "0"
# Terminal persisted run_deliveries rows and background_jobs rows follow
# configurable retention too (#457 review fix for #452).
HISTORY_DELIVERY_RETENTION_DAYS = int(
    _env("ANVIL_HISTORY_DELIVERY_RETENTION_DAYS", "30"))
HISTORY_BACKGROUND_JOB_RETENTION_DAYS = int(
    _env("ANVIL_HISTORY_BACKGROUND_JOB_RETENTION_DAYS", "30"))

# 投递队列老化：排队超过 N 秒的消息逐步提升优先级，避免持续到来的
# return/delegation 把普通步骤长期压住（0 关闭老化）。
DELIVERY_QUEUE_AGING_SECONDS = float(
    _env("ANVIL_DELIVERY_QUEUE_AGING_SECONDS", "120"))
DELIVERY_QUEUE_AGING_STEP = int(
    _env("ANVIL_DELIVERY_QUEUE_AGING_STEP", "10"))
# 每角色内存队列上限（#445 背压）：超出的 run 仍保留在持久化 run_deliveries
# 排队状态中，只把内存里的轻量引用限制在此深度内，并产生可观测背压信号。
DELIVERY_QUEUE_MAX_DEPTH = max(1, int(
    _env("ANVIL_DELIVERY_QUEUE_MAX_DEPTH", "100")))
# #444/#457: persisted delivery failures retry with exponential backoff until
# the attempt budget is exhausted; queued rows record next_delivery_at/reason.
DELIVERY_RETRY_MAX_ATTEMPTS = max(1, int(
    _env("ANVIL_DELIVERY_RETRY_MAX_ATTEMPTS", "3")))
DELIVERY_RETRY_BACKOFF_SECONDS = max(0.0, float(
    _env("ANVIL_DELIVERY_RETRY_BACKOFF_SECONDS", "30")))
DELIVERY_RETRY_MAX_BACKOFF_SECONDS = max(
    DELIVERY_RETRY_BACKOFF_SECONDS,
    float(_env("ANVIL_DELIVERY_RETRY_MAX_BACKOFF_SECONDS", "600")))

# #454 角色常驻进程内存治理：按最大连续轮次或单角色进程树 RSS 预算计划内回收。
# 0 关闭对应触发条件；空闲回收沿用 ROLE_IDLE_RELEASE_MINUTES。
ROLE_MAX_CONSECUTIVE_TURNS = int(
    _env("ANVIL_ROLE_MAX_CONSECUTIVE_TURNS", "100"))
ROLE_RSS_BUDGET_MIB = int(_env("ANVIL_ROLE_RSS_BUDGET_MIB", "1536"))
ROLE_RSS_SAMPLE_INTERVAL_SECONDS = float(
    _env("ANVIL_ROLE_RSS_SAMPLE_INTERVAL_SECONDS", "5"))

# 委派被治理闸门阻塞超过该阈值后，升级为可见 inbox/mention 告警。
STARVATION_ALERT_SECONDS = float(
    _env("ANVIL_STARVATION_ALERT_SECONDS", "120"))

# 运行态对账：超过该时长的 running/suspended run 或 running workflow 视为陈旧。
RECONCILE_STALE_HOURS = float(_env("ANVIL_RECONCILE_STALE_HOURS", "24"))
# 活跃任务上无步骤的 suspended/idle reply/mention run 的有界 TTL：超时终态化为
# abandoned（不物理删除，排除 waiting_human/clarify/step run）。
SUSPENDED_IDLE_RUN_TTL_SECONDS = float(
    _env("ANVIL_SUSPENDED_IDLE_RUN_TTL_SECONDS", str(24 * 3600)))
SUSPENDED_IDLE_TTL_SECONDS = SUSPENDED_IDLE_RUN_TTL_SECONDS
# P6: step-less run repeatedly suspended idle without new messages is
# abandoned after this many consecutive idle suspensions (0 disables).
SUSPENDED_IDLE_MAX_SUSPENDS = int(
    _env("ANVIL_SUSPENDED_IDLE_MAX_SUSPENDS", "3"))
# v1.70 P2-1 / #164：对账 phase 稳态只读，漂移修复只能由 human 显式触发。
# 置 1 临时恢复旧版 tick 内自动修复（保留一个 release）。
SCHEDULER_RECONCILE_AUTO_REPAIR = (
    _env("ANVIL_SCHEDULER_RECONCILE_AUTO_REPAIR", "0") != "0")

# Cleaner：本地检查角色 MEMORY.md 体积（零 token），超限时给该角色排一次自修剪提醒（每天至多一次）。
CLEANER_ENABLED = _env("ANVIL_CLEANER", "1") != "0"
CLEANER_MAX_BYTES = int(_env("ANVIL_CLEANER_MAX_BYTES", "12000"))

# v1.62 #13 运行上限（运行参数，不是预注册阈值）：提交时记录 git numstat；
# 每片 diff 行数或每任务总时长超限时升级人工，不硬失败。diff 上限初始 400 行
# 占位，试点阶段一按 P90 重算；0 表示不设上限。时长上限由试点阶段二基线算出，
# 算出前默认 0（只记录、不升级）。ANVIL_RUN_CAP_ENFORCE=0 时阶段一只记录不执行。
RUN_CAP_ENFORCE = _env("ANVIL_RUN_CAP_ENFORCE", "1") != "0"
DIFF_CAP_LINES = int(_env("ANVIL_DIFF_CAP_LINES", "400"))
TASK_DURATION_CAP_SECONDS = float(
    _env("ANVIL_TASK_DURATION_CAP_SECONDS", "0"))

# 工作流步骤停滞看门狗：步骤 run 挂起且无活动超过阈值 → 唤醒角色续跑；超过次数后交给自动恢复。
STEP_NUDGE_SECONDS = float(_env("ANVIL_STEP_NUDGE_SECONDS", "600"))
# 空闲挂起的步骤 run（agent 结束 turn 但步骤仍未提交）很快就补一次继续，
# 不必等满 10 分钟；等待人类/外部工作的挂起不走这条路径。
# #370：30 秒会把「仍在正常推进」的步骤也频繁唤醒，放宽到 120 秒。
STEP_IDLE_NUDGE_SECONDS = float(
    _env("ANVIL_STEP_IDLE_NUDGE_SECONDS", "120"))
STEP_MAX_NUDGES = int(_env("ANVIL_STEP_MAX_NUDGES", "3"))
# #370：步骤级总唤醒预算。每次 watchdog nudge 记 1 个唤醒，每次自动恢复记
# STEP_MAX_NUDGES 个（恢复会重开一次尝试）。预算 = nudge_count +
# recovery_count * STEP_MAX_NUDGES；在再 nudge / 再恢复之前检查，超限则用
# 非可重试的 step_wake_budget_exhausted 失败步骤、升级一次人工，此后不再
# nudge 或自动恢复。<=0 关闭预算；ANVIL_STEP_WAKE_BUDGET_ENFORCE=0 回滚整个
# 新行为（保留旧的 nudge/恢复上限）。
STEP_WAKE_BUDGET = int(_env("ANVIL_STEP_WAKE_BUDGET", "6"))
STEP_WAKE_BUDGET_ENFORCE = (
    _env("ANVIL_STEP_WAKE_BUDGET_ENFORCE", "1") != "0")

# 自动可靠性恢复：进程崩溃/超时/上下文溢出/步骤停滞等技术性失败，先按指数退避自动
# 重排队重试，不 @human（人类可能不在场）；超过预算才判失败并留非阻塞通知。
# 人工确认点（评审/gate/审批）不受影响，仍走 HITL。
AUTO_RECOVER_ENABLED = _env("ANVIL_AUTO_RECOVER", "1") != "0"
# #370：10 次自动恢复会在同一 Slice 上反复重读上下文；收紧到 3 次。
AUTO_RECOVER_MAX_ATTEMPTS = int(_env("ANVIL_AUTO_RECOVER_MAX_ATTEMPTS", "3"))

# #505/#507: automatic evidence and non-evidence Context remediation fallback.
# When a running workflow's Slice is deterministically blocked on missing
# upstream Agent Evidence / requirements / candidate (legacy or partial gap) or
# on missing split_plan / working_set / entry_materials / derived blocks, the
# scheduler rebuilds idempotently or creates a same-Slice new Attempt with a
# structured handoff. Default on; disabling makes zero automatic state
# changes. MAX_ATTEMPTS is per strategy per Slice.
EVIDENCE_REMEDIATION_ENABLED = _env(
    "ANVIL_EVIDENCE_REMEDIATION_ENABLED", "1") != "0"
EVIDENCE_REMEDIATION_MAX_ATTEMPTS = int(
    _env("ANVIL_EVIDENCE_REMEDIATION_MAX_ATTEMPTS", "1"))
# #506: persisted automatic retry backoff for the escalation ladder. The
# first scheduled wait is BASE; each further consecutive round multiplies by
# FACTOR and is capped at MAX (never unbounded, never zero-tight-loop).
EVIDENCE_REMEDIATION_BACKOFF_SECONDS = max(0.0, float(
    _env("ANVIL_EVIDENCE_REMEDIATION_BACKOFF_SECONDS", "30")))
EVIDENCE_REMEDIATION_BACKOFF_FACTOR = max(1.0, float(
    _env("ANVIL_EVIDENCE_REMEDIATION_BACKOFF_FACTOR", "2")))
EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS = max(
    EVIDENCE_REMEDIATION_BACKOFF_SECONDS,
    float(_env("ANVIL_EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS", "1800")))

# v1.84 mention delivery outbox：调度器按退避唤醒未被请求内消费的投递。
# 最多尝试次数与每次失败后的等待秒数（逗号分隔，缺省 30s/2m/10m）。
MENTION_DELIVERY_MAX_ATTEMPTS = int(
    _env("ANVIL_MENTION_DELIVERY_MAX_ATTEMPTS", "3"))
MENTION_DELIVERY_BACKOFF = tuple(
    int(part) for part in
    _env("ANVIL_MENTION_DELIVERY_BACKOFF", "30,120,600").split(",")
    if part.strip()) or (30, 120, 600)
MENTION_DELIVERY_BATCH = int(_env("ANVIL_MENTION_DELIVERY_BATCH", "50"))
# 目标 run 处于 submitted/reviewing 等临时不可投递态时的延后重投间隔（秒）；
# 延后不计入失败重试预算，也不生成 L3 不可达运维卡。
MENTION_DELIVERY_DEFER_SECONDS = int(
    _env("ANVIL_MENTION_DELIVERY_DEFER_SECONDS", "300"))
# H7: 平台状态自愈。默认关闭；开启后 scheduler tick 自动修复安全类缺陷
# （孤儿 run / 非 running 步骤的过期 lease / step-run 脱钩 / 过期 token），
# 风险类只生成 l3_ops 运维待办，不自动推进等待人工的状态。
HITL_SELF_HEAL_ENABLED = _env("ANVIL_HITL_SELF_HEAL_ENABLED", "0") == "1"
HITL_SELF_HEAL_MAX_PER_TICK = int(
    _env("ANVIL_HITL_SELF_HEAL_MAX_PER_TICK", "20"))
HITL_SELF_HEAL_FAILURE_THRESHOLD = int(
    _env("ANVIL_HITL_SELF_HEAL_FAILURE_THRESHOLD", "2"))
# H9: consecutive rejects at one decision point before the automatic
# reject -> rework loop stops and one structured l1_gate escalation todo is
# raised. 0 disables the threshold (per-step max_rework still applies).
HITL_REWORK_ESCALATE_AFTER = int(
    _env("ANVIL_HITL_REWORK_ESCALATE_AFTER", "3"))
# #371: clarification round budget. The legacy hard-coded value was 10; keep it
# as the default so existing behaviour is unchanged, while allowing smaller
# budgets (recommended: 6) to bound automatic clarification loops. The final
# configured round still forces a complete draft (must_conclude).
CLARIFY_MAX_ROUNDS = max(
    1, int(_env("ANVIL_CLARIFY_MAX_ROUNDS", "10")))
# #371: when > 0, clamp unlimited decision rework (-1) to this ceiling at
# workflow creation/advance so an automatic reject -> rework loop cannot grow
# without bound. 0 (default) disables clamping and preserves -1 semantics.
MAX_REWORK_CEILING = max(
    0, int(_env("ANVIL_MAX_REWORK_CEILING", "0")))

# H11: SLA defaults and overrides for human todos. ``due_at`` is derived on
# upsert when the producer does not supply one. The defaults live in
# ``services.hitl_metrics``; this map allows overriding them via JSON, e.g.
# ``ANVIL_HITL_SLA_HOURS='{"l2_request": 2, "critical": 1}'``.
# Keys: kind names (l1_gate/l2_request/l3_ops/l4_notice), condition names
# (critical/irreversible) or ``kind:action``. A null value disables the SLA.
def _json_map(name: str, default: str = "{}") -> dict:
    try:
        value = json.loads(_env(name, default))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


HITL_SLA_HOURS: dict[str, float | None] = {
    str(key): (None if value is None else float(value))
    for key, value in _json_map("ANVIL_HITL_SLA_HOURS").items()
}
# The SLA phase only computes overdue state and writes at most one reminder
# audit per todo per day; it never changes todo state or creates decisions.
HITL_SLA_ENABLED = _env("ANVIL_HITL_SLA_ENABLED", "1") != "0"

# 派遣子任务：最多沿 source_task_id 链嵌套几层；Agent 之间 mention 自动派遣默认关闭。
# 人类 @ 与显式 context_mode=dispatch 不受此开关限制。
DISPATCH_MAX_DEPTH = int(_env("ANVIL_DISPATCH_MAX_DEPTH", "2"))
DISPATCH_AUTO_FROM_MENTION = _env(
    "ANVIL_DISPATCH_AUTO_FROM_MENTION", "0").strip().lower() in ("1", "true", "yes", "on")
DISPATCH_RETURN_MAX_ATTEMPTS = int(
    _env("ANVIL_DISPATCH_RETURN_MAX_ATTEMPTS", "5"))
DISPATCH_RETURN_WAIT_SECONDS = float(
    _env("ANVIL_DISPATCH_RETURN_WAIT_SECONDS", "900"))
# 连续瞬态失败的退避曲线（秒）：2m / 5m / 10m / 30m；达到阈值后按曲线打开熔断。
DISPATCH_TRANSIENT_BACKOFF_SECONDS = tuple(
    float(x) for x in _env(
        "ANVIL_DISPATCH_TRANSIENT_BACKOFF_SECONDS",
        "120,300,600,1800").split(",") if x.strip())
DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD = int(
    _env("ANVIL_DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD", "3"))
# 配额/限流后的 runtime 冷却窗：窗内同 runtime 的任务都暂停派遣。
DISPATCH_QUOTA_COOLDOWN_SECONDS = float(
    _env("ANVIL_DISPATCH_QUOTA_COOLDOWN_SECONDS", "1800"))
# A6: provider quota/rate-limit step failures schedule an automatic retry
# instead of staying failed forever. The delay defaults to the quota cool-down
# (0 => use DISPATCH_QUOTA_COOLDOWN_SECONDS). Set ANVIL_PROVIDER_STEP_AUTO_RETRY=0
# to restore the previous terminal-failure behaviour.
PROVIDER_STEP_AUTO_RETRY_ENABLED = (
    _env("ANVIL_PROVIDER_STEP_AUTO_RETRY", "1") != "0")
PROVIDER_STEP_AUTO_RETRY_SECONDS = float(
    _env("ANVIL_PROVIDER_STEP_AUTO_RETRY_SECONDS", "0"))
# A3/A5 automatic repair pass: stale provider escalation cards and bounded
# step-less run cleanup. Daily cap covers all auto-heal actions combined.
AUTO_HEAL_ENABLED = _env("ANVIL_AUTO_HEAL", "1") != "0"
AUTO_HEAL_DAILY_LIMIT = int(_env("ANVIL_AUTO_HEAL_DAILY_LIMIT", "200"))
# A5/A8: reserve execution slots for workflow step runs so background
# step-less runs (mentions, reminders, planning) cannot fill the runtime/system
# pools and starve pending steps. Applied only to step-less admission; caps
# <= 1 are never reduced to zero.
STEP_LESS_RESERVE_RUNTIME = int(
    _env("ANVIL_STEP_LESS_RESERVE_RUNTIME", "1"))
STEP_LESS_RESERVE_SYSTEM = int(
    _env("ANVIL_STEP_LESS_RESERVE_SYSTEM", "1"))
# 父 step 等待委派负责人干活时，看门狗最多静默多久（秒）；超时后恢复 nudge，
# 由父 step 明确上报/等待人工处理，避免无限期静默。
DELEGATION_WAIT_SECONDS = float(
    _env("ANVIL_DELEGATION_WAIT_SECONDS", "21600"))
# 唤醒队列在 processing 状态的租约：调度器崩溃后超过该时长重新排队。
WAKE_REQUEST_LEASE_SECONDS = float(
    _env("ANVIL_WAKE_REQUEST_LEASE_SECONDS", "120"))
# 目标仍 running/pump 失败时的最大重试次数；超过后保留 wake_note 并放弃本次请求。
WAKE_REQUEST_MAX_ATTEMPTS = int(
    _env("ANVIL_WAKE_REQUEST_MAX_ATTEMPTS", "24"))
CONTEXT_RETURN_MAX_ATTEMPTS = int(
    _env("ANVIL_CONTEXT_RETURN_MAX_ATTEMPTS", "5"))
CONTEXT_RETURN_BACKOFF_SECONDS = float(
    _env("ANVIL_CONTEXT_RETURN_BACKOFF_SECONDS", "30"))
# 回切标记最多阻塞多久（秒）；超过后 resolver/看门狗都不再等待。
CONTEXT_RETURN_MAX_WAIT_SECONDS = float(
    _env("ANVIL_CONTEXT_RETURN_MAX_WAIT_SECONDS", "900"))
AUTO_RECOVER_BACKOFF_SECONDS = float(_env("ANVIL_AUTO_RECOVER_BACKOFF_SECONDS", "120"))
AUTO_RECOVER_MAX_BACKOFF_SECONDS = float(_env("ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS", "1800"))

# 非 workflow 的普通任务/回复/派遣 run 失败后的自动恢复。
RUN_AUTO_RECOVER_ENABLED = _env("ANVIL_RUN_AUTO_RECOVER", "1") != "0"
RUN_AUTO_RECOVER_MAX_ATTEMPTS = int(
    _env("ANVIL_RUN_AUTO_RECOVER_MAX_ATTEMPTS", "3"))
RUN_AUTO_RECOVER_MAX_AGE_SECONDS = float(
    _env("ANVIL_RUN_AUTO_RECOVER_MAX_AGE_SECONDS", "86400"))

# v1.87 #368：技术失败（超时/进程丢失/环境错误/崩溃/供应商错误）在重试前清空该
# Slice 的 Native Session，并注入 ≤500 token 的结构化失败注记；人工驳回/返工/澄清
# 保留原会话，后端重启（system_restart）不算 agent 失败。默认开启，设 0 可回滚到
# 旧行为（沿用原会话重试，不注入技术失败注记）。
TECHNICAL_FAILURE_FRESH_CONTEXT = _env(
    "ANVIL_TECHNICAL_FAILURE_FRESH_CONTEXT", "1") != "0"

# #369: 单 Run token 预算。0 = 关闭。试点上限按已完成 Run 的 P95 推导：
# 参考 workload 的 P95 ≈ 17.5M，取约 1.7 倍即 30M 作为首批试点上限。
RUN_TOKEN_BUDGET = int(_env("ANVIL_RUN_TOKEN_BUDGET", "0"))
# shadow（默认）：只写 warning/exceeded 审计；enforce：失败 Run、跳过自动恢复并
# 创建 l3_ops HumanTodo，由人决定提高预算或拆分 Slice。
RUN_TOKEN_BUDGET_MODE = _env(
    "ANVIL_RUN_TOKEN_BUDGET_MODE", "shadow").strip().lower()
if RUN_TOKEN_BUDGET_MODE not in ("shadow", "enforce"):
    raise RuntimeError(
        "ANVIL_RUN_TOKEN_BUDGET_MODE must be 'shadow' or 'enforce'")
RUN_TOKEN_BUDGET_WARN_RATIO = float(
    _env("ANVIL_RUN_TOKEN_BUDGET_WARN_RATIO", "0.8"))

# #376: 聚合预算。0 = 关闭。SLICE 级按 (task_id, step_id) 汇总所有 Run；
# LOGICAL_STEP 级按 (task_id, loop_id, body_step_id) 汇总所有 Cycle。
# 模式可独立于单 Run：默认沿用 RUN_TOKEN_BUDGET_MODE（shadow → enforce）。
STEP_TOKEN_BUDGET = int(_env("ANVIL_STEP_TOKEN_BUDGET", "0"))
LOGICAL_STEP_TOKEN_BUDGET = int(_env("ANVIL_LOGICAL_STEP_TOKEN_BUDGET", "0"))
STEP_TOKEN_BUDGET_MODE = _env(
    "ANVIL_STEP_TOKEN_BUDGET_MODE", RUN_TOKEN_BUDGET_MODE).strip().lower()
if STEP_TOKEN_BUDGET_MODE not in ("shadow", "enforce"):
    raise RuntimeError(
        "ANVIL_STEP_TOKEN_BUDGET_MODE must be 'shadow' or 'enforce'")
STEP_TOKEN_BUDGET_WARN_RATIO = float(
    _env("ANVIL_STEP_TOKEN_BUDGET_WARN_RATIO",
         str(RUN_TOKEN_BUDGET_WARN_RATIO)))

# ---- v1.70 rollback flags (new path default, old path kept for one release) ----
# 1) 重启恢复：默认每 tick 常规阶段；关闭后回到 v1.69 的「启动后成功一次即停止」
#    一次性恢复（被角色忙/退避跳过的 run 不再在后续 tick 重试）。
RESTART_RECOVERY_RECURRING = _env(
    "ANVIL_RESTART_RECOVERY_RECURRING", "1") != "0"
# 2) 状态 CAS：默认所有带 from_statuses 的迁移严格 CAS；关闭后忽略
#    from_statuses，回到 v1.69 的无守卫写入（仅用于回滚排障）。
STRICT_STATE_CAS = _env("ANVIL_STRICT_STATE_CAS", "1") != "0"
# 3) SSE：默认事件驱动（有界队列、按变化发布）；关闭后回到旧的每 5 秒无条件
#    广播 + 无界队列。
SSE_EVENT_DRIVEN = _env("ANVIL_SSE_EVENT_DRIVEN", "1") != "0"
# 4) SQLite 同步模式沿用 ANVIL_SQLITE_SYNC（NORMAL 默认 / FULL 回滚），见
#    SQLITE_SYNC 与 db.connection._apply_connection_pragmas。
# 5) 前端共享查询缓存开关在 frontend/src/queryCache.ts（运行时
#    setQueryCacheEnabled(false) 回退到逐个请求）。

# Agent 自行扩展团队（Raft 风格）：继承创建者 runtime；受每日配额与总角色数限制。
AGENT_ROLE_EXPAND_DAILY = int(_env("ANVIL_AGENT_ROLE_EXPAND_DAILY", "3"))
MAX_ROLES = int(_env("ANVIL_MAX_ROLES", "20"))

# 自动派发（默认关）：todo 任务是否由调度器自动 wake 第一个角色。关闭时派发完全由「指派并执行」手动决定。
AUTO_DISPATCH = _env("ANVIL_AUTO_DISPATCH", "0") == "1"

# 任务 → 知识 repo 自动绑定（2026-10-24）。
# 执行仓库仍是单值 tasks.repo；这里是多值 knowledge repos，仅影响 lessons/notes 检索。
KNOWLEDGE_REPOS_ENABLED = _env("ANVIL_KNOWLEDGE_REPOS", "1") != "0"
KNOWLEDGE_BINDING_MODE = _env("ANVIL_KNOWLEDGE_BINDING_MODE", "auto")  # off|suggest|auto
KNOWLEDGE_BINDING_HIGH = float(_env("ANVIL_KNOWLEDGE_BINDING_HIGH", "0.62"))
KNOWLEDGE_BINDING_SUGGEST = float(_env("ANVIL_KNOWLEDGE_BINDING_SUGGEST", "0.38"))
KNOWLEDGE_BINDING_MAX_REPOS = int(_env("ANVIL_KNOWLEDGE_BINDING_MAX_REPOS", "3"))
KNOWLEDGE_BINDING_GAP = float(_env("ANVIL_KNOWLEDGE_BINDING_GAP", "0.15"))
# 共享经验软阈值：只统计 approved + active + ready；达到后仅提示复审，不阻断批准。
SHARED_LESSON_SOFT_CAP = int(_env("ANVIL_SHARED_LESSON_SOFT_CAP", "80"))
# 共享经验检索模式：legacy（旧选法）| shadow（注入旧结果、记录新候选）| relevance（注入新结果）。
# v1.88.0 默认 relevance（作用域/质量门修好后默认开启）；设为 shadow/legacy 可回滚。
LESSON_RETRIEVAL_MODE = _env("ANVIL_LESSON_RETRIEVAL_MODE", "relevance").strip().lower()
LESSON_RETRIEVAL_LIMIT = int(_env("ANVIL_LESSON_RETRIEVAL_LIMIT", "4"))
LESSON_RETRIEVAL_BUDGET_CHARS = int(
    _env("ANVIL_LESSON_RETRIEVAL_BUDGET_CHARS", "1500"))
# 确定性打分的最低相关度；低于它视为“任务不需要这条经验”，返回零条。
LESSON_RETRIEVAL_MIN_SCORE = float(
    _env("ANVIL_LESSON_RETRIEVAL_MIN_SCORE", "0.5"))
# 召回事件保留天数；写入时顺带清理更早事件，避免表无限增长。
LESSON_RETRIEVAL_EVENT_RETENTION_DAYS = int(
    _env("ANVIL_LESSON_RETRIEVAL_EVENT_RETENTION_DAYS", "30"))
# 共享经验整合（#322 L2）：shadow 只做决策与审计，enforce 才会由薄 apply 写库。
# v1.88.0 默认 enforce（作用域/质量门修好后默认开启）；回滚方式：
# 环境变量 ANVIL_LESSON_CONSOLIDATION_MODE=shadow + 重启。
# 不登记到 services.features.FLAGS：该表只接受布尔开关，而这里是
# shadow|enforce 字符串模式，布尔转换会把模式误写成 True/False。
LESSON_CONSOLIDATION_MODE = _env(
    "ANVIL_LESSON_CONSOLIDATION_MODE", "enforce").strip().lower()
# 工具页「功能开关」的动态布尔镜像：默认跟随上面的环境变量模式；开关切换时
# features 会同步回 LESSON_CONSOLIDATION_MODE，避免两个来源分叉。
LESSON_CONSOLIDATION_ENFORCE = (
    _env("ANVIL_LESSON_CONSOLIDATION_ENFORCE",
         "1" if LESSON_CONSOLIDATION_MODE == "enforce" else "0") == "1")
# 相似度 >= auto_merge 才能自动合并/替换；[ambiguous, auto_merge) 进人工例外队列。
LESSON_CONSOLIDATION_AUTO_MERGE_SCORE = float(
    _env("ANVIL_LESSON_CONSOLIDATION_AUTO_MERGE_SCORE", "0.85"))
LESSON_CONSOLIDATION_AMBIGUOUS_SCORE = float(
    _env("ANVIL_LESSON_CONSOLIDATION_AMBIGUOUS_SCORE", "0.60"))
# 每次池扫描的有界上限；留作按 repo 轮转的预算（这是“处理哪些卡”的切片，
# 不再是“拿来比较的候选上限”）。
LESSON_CONSOLIDATION_POOL_LIMIT = int(
    _env("ANVIL_LESSON_CONSOLIDATION_POOL_LIMIT", "200"))
LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS = int(
    _env("ANVIL_LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS", "3600"))
# 候选生成上限：同 repo 取 token 重叠 top-K，其他 repo 取 top-M 用于 link
# suggestion；精确指纹命中永远包含。两者只约束比较集，不影响相似度算法。
LESSON_CONSOLIDATION_CANDIDATE_LIMIT = int(
    _env("ANVIL_LESSON_CONSOLIDATION_CANDIDATE_LIMIT", "100"))
LESSON_CONSOLIDATION_CROSS_REPO_LIMIT = int(
    _env("ANVIL_LESSON_CONSOLIDATION_CROSS_REPO_LIMIT", "20"))
# #323 L3: enforce 模式下，质量门通过且判定为 new 的卡自动批准；默认开启。
LESSON_CONSOLIDATION_AUTO_APPROVE = _env(
    "ANVIL_LESSON_CONSOLIDATION_AUTO_APPROVE", "1") == "1"
# #325: supersede 只能在可撤销窗口内回滚（默认 7 天）；超窗的历史替换拒绝撤销。
LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS = int(
    _env("ANVIL_LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS", "604800"))
# Phase 1：主题知识库自动识别/创建；<50% 时在 task workspace 内建任务级知识库。
KNOWLEDGE_REPO_CREATE_MODE = _env("ANVIL_KNOWLEDGE_REPO_CREATE_MODE", "auto")  # auto|suggest|off
KNOWLEDGE_REPO_CREATE_THRESHOLD = float(
    _env("ANVIL_KNOWLEDGE_REPO_CREATE_THRESHOLD", "0.5"))
# Phase 2：任务执行经验自动草稿（proposed，人工批准）；默认开启，可在「工具」页关闭。
EXPERIENCE_CAPTURE_ENABLED = _env("ANVIL_EXPERIENCE_CAPTURE", "1") == "1"
# 任务完成后的知识收割：自动生成 when(task done) 提醒，触发 Cindy 收割任务/主题/频道知识。
KNOWLEDGE_HARVEST_REMINDER_ENABLED = _env(
    "ANVIL_KNOWLEDGE_HARVEST_REMINDER", "1") != "0"
# 知识质量：人工按需 LLM 清洗（默认关闭；不自动批准）。
KNOWLEDGE_LLM_CLEANING_ENABLED = _env(
    "ANVIL_KNOWLEDGE_LLM_CLEANING", "0") == "1"
# v1.51 Cindy 规划前澄清：首次规划阶段先澄清再规划；默认开启。
CINDY_CLARIFICATION_ENABLED = _env("ANVIL_CINDY_CLARIFICATION", "1") != "0"
# v1.66 规划链路总开关：关闭后子开关一并回退。注意提示词已外置为模板，
# 完整回退到 v1.65 的 Python 字符串提示词仍需版本回滚。
PLANNING_V2 = _env("ANVIL_PLANNING_V2", "1") != "0"
# 澄清轮次统计：默认只统计带合法 anvil-questions 块的问题批次（同一回合
# 按 run_id 去重）；打开回滚开关 ANVIL_CLARIFY_ROUNDS_ANY_MENTION=1 后
# 回退旧规则——任意 planner→human mention 都计一轮。
CLARIFY_ROUNDS_ANY_MENTION = PLANNING_V2 and _env(
    "ANVIL_CLARIFY_ROUNDS_ANY_MENTION", "0") == "1"

# v1.50 角色 RSI：v1.88.0 起默认开启（仍需角色 definition.rsi.enabled）；
# 设置为 ANVIL_ROLE_RSI=0 可整体回滚。
ROLE_RSI_ENABLED = _env("ANVIL_ROLE_RSI", "1") == "1"
# v1.85 ticket 03: shadow role execution evaluation (compute + persist).
# Default off; opening it never changes task status or review behavior.
ROLE_EVALUATION_ENABLED = _env("ANVIL_ROLE_EVALUATION", "0") == "1"
# v1.85 ticket 06/07: read-only role execution evaluation UI (task-detail card
# and role-page aggregate). Independent of ROLE_EVALUATION_ENABLED so historical
# rows stay readable after the compute flag is rolled back. Default off; the
# read APIs are always served.
ROLE_EVALUATION_UI = _env("ANVIL_ROLE_EVALUATION_UI", "0") == "1"
# v1.85 ticket 08: optional human calibration endpoint. Default off; the
# read-only system evaluations remain available regardless.
ROLE_EVALUATION_HUMAN = _env("ANVIL_ROLE_EVALUATION_HUMAN", "0") == "1"
# v1.85 ticket 11 (Phase 4): expose a redacted evaluation aggregate to RSI
# evidence and ``rsi show``. Default off; never enters soak / promotion /
# rollback / readiness.
ROLE_EVALUATION_RSI_EVIDENCE = _env(
    "ANVIL_ROLE_EVALUATION_RSI_EVIDENCE", "0") == "1"
# #334 release gate: autonomous knowledge generation stays off until the
# untrusted-data boundary (scope filtering, no Charter override, no tool grant,
# prompt-injection rejection) is verified. Flip to "1" only after that suite is
# green.
ROLE_RSI_AUTONOMOUS_KNOWLEDGE = _env(
    "ANVIL_ROLE_RSI_AUTONOMOUS_KNOWLEDGE", "0") == "1"
ROLE_RSI_REFLECTION = _env("ANVIL_ROLE_RSI_REFLECTION", "1") == "1"
# v1.85: every human-approval RSI candidate must carry a promote verdict from
# the automatic evaluator. Auto-enqueue is on by default; the suite is the
# hidden replay set used for the comparison.
ROLE_RSI_EVAL_AUTO = _env("ANVIL_ROLE_RSI_EVAL_AUTO", "1") == "1"
ROLE_RSI_EVAL_SUITE = (
    _env("ANVIL_ROLE_RSI_EVAL_SUITE", "default").strip() or "default")
# #367: reuse a baseline replay across candidates when the suite, baseline
# version, item, eval config and baseline working set are all unchanged.
# Candidate replays are never cached. Default on; roll back via
# ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE=0 or the matching feature flag.
ROLE_RSI_EVAL_BASELINE_CACHE = _env(
    "ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE", "1") == "1"
ROLE_RSI_AUTO_ROLLBACK = _env("ANVIL_ROLE_RSI_AUTO_ROLLBACK", "1") == "1"
ROLE_RSI_RUBRIC_JUDGE = _env("ANVIL_ROLE_RSI_RUBRIC_JUDGE", "0") == "1"
ROLE_RSI_LOCK_STRATEGY = _env("ANVIL_ROLE_RSI_LOCK_STRATEGY", "0") == "1"
# Strategy publishing ships off: candidate code stays, but apply/publish
# entries refuse Strategy edits until a human explicitly enables it (#333).
ROLE_RSI_STRATEGY_PUBLISHING = _env(
    "ANVIL_ROLE_RSI_STRATEGY_PUBLISHING", "0") == "1"
ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS = int(
    _env("ANVIL_ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS", "2"))
# v1.85.1 #336: completion-path RSI overhead budget (p95, milliseconds).
ROLE_RSI_COMPLETION_P95_TARGET_MS = float(
    _env("ANVIL_ROLE_RSI_COMPLETION_P95_TARGET_MS", "50"))
RUNTIME_PROPOSALS_ENABLED = _env("ANVIL_RUNTIME_PROPOSALS", "1") == "1"
RUNTIME_PROPOSAL_DETECTOR = _env("ANVIL_RUNTIME_PROPOSAL_DETECTOR", "0") == "1"

# Phase 3：检索最低分 + 单任务上下文预算（0=关闭，按模型窗口 CIC 阈值）。
# 基线校准：BM25/元数据重排后的分数偏低；0.05 只过滤明显噪声，保留精确关键词命中。
KNOWLEDGE_MIN_SCORE = float(_env("ANVIL_KNOWLEDGE_MIN_SCORE", "0.05"))
TASK_CONTEXT_BUDGET_TOKENS = int(
    _env("ANVIL_TASK_CONTEXT_BUDGET_TOKENS", "200000"))
KNOWLEDGE_CATALOG_TTL = float(_env("ANVIL_KNOWLEDGE_CATALOG_TTL", "30"))
KNOWLEDGE_CATALOG_MAX_REPOS = int(_env("ANVIL_KNOWLEDGE_CATALOG_MAX_REPOS", "200"))
# tagless：无 tags 的任务走 Cindy；always：所有新任务都走；off：只做确定性匹配。
KNOWLEDGE_CINDY_MODE = _env("ANVIL_KNOWLEDGE_CINDY_MODE", "tagless")
# 无任务上下文（reminder/直聊）的知识范围：all（现状）或 shared。
KNOWLEDGE_TASKLESS_SCOPE = _env("ANVIL_KNOWLEDGE_TASKLESS_SCOPE", "all")

# v1.87 #365 每日复盘活动门控。整体开关关闭后不再自动创建复盘 reminder；
# 活动门控关闭后恢复「每天固定触发」的旧行为。lookback 内没有任何
# Run/活动/笔记时，自动复盘 reminder 只推进 next_fire_at，不创建 Run。
DAILY_REVIEW_ENABLED = _env("ANVIL_DAILY_REVIEW", "1") != "0"
DAILY_REVIEW_ACTIVITY_GATE = _env(
    "ANVIL_DAILY_REVIEW_ACTIVITY_GATE", "1") != "0"
DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS = float(
    _env("ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS", "24"))

# v1.87 #364 无任务 aux Run 使用独立的 aux:<run_id> 会话槽，不再续跑
# 几个月未更换的 __global__ 会话（每日复盘、提醒、lesson/note 补齐）。
# 关闭后 aux 调用方回退到旧 __global__ 槽；默认开启，可一键回滚。
AUX_FRESH_CONTEXT = _env("ANVIL_AUX_FRESH_CONTEXT", "1") != "0"

# v1.30 频道/任务知识作用域。频道知识默认关闭，先按试点指标验证。
CHANNEL_KNOWLEDGE_ENABLED = _env("ANVIL_CHANNEL_KNOWLEDGE", "0") == "1"
CHANNEL_KNOWLEDGE_CIC_CHARS = int(_env("ANVIL_CHANNEL_KNOWLEDGE_CIC_CHARS", "1200"))
TASK_KNOWLEDGE_ENABLED = _env("ANVIL_TASK_KNOWLEDGE", "1") != "0"

# Phase 0：任务工作空间 / 延迟投影 / 上下文清单 / 角色准则。
TASK_WORKSPACE_ENABLED = _env("ANVIL_TASK_WORKSPACE", "1") != "0"
TASK_WORKSPACE_RETENTION_DAYS = int(
    _env("ANVIL_TASK_WORKSPACE_RETENTION_DAYS", "30"))
TASK_WORKSPACE_CLEANUP_ENABLED = _env(
    "ANVIL_TASK_WORKSPACE_CLEANUP", "1") != "0"
DEFERRED_PROJECTION = _env("ANVIL_DEFERRED_PROJECTION", "1") != "0"
CONTEXT_MANIFEST_ENABLED = _env("ANVIL_CONTEXT_MANIFEST", "1") != "0"
# #363：工作区指令文件只写 L0 稳定前缀（系统提示/职责/instruction/workflow/原则），
# 易变的任务/频道/主题知识、笔记、经验与任务正文改由 Context Packet 与唤醒增量投递，
# 保证 prompt cache 前缀在会话内字节稳定。默认关闭（保守上线），关闭即恢复旧投影。
PROJECTION_STABLE_ONLY = _env("ANVIL_PROJECTION_STABLE_ONLY", "0") == "1"
# #377：每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件），
# 并从任务状态重建后写入 notes 存储，使轮换/换会话后仍可恢复。默认关闭（先
# shadow）；设 ANVIL_RECITATION=1 开启，设为 0 即回退到 v1.86 的唤醒布局。
RECITATION_ENABLED = _env("ANVIL_RECITATION", "0") == "1"
# #373：冷包投递时投影只写 L0 稳定层，并在包内跳过投影已注入的原则；reply
# 触发消息只保留在阶段输入里。设为 0 可回退到旧投影 + 完整包。
CONTEXT_PACKET_DEDUPE = _env("ANVIL_CONTEXT_PACKET_DEDUPE", "1") != "0"
# #374：JIT 知识检索 + L0–L3 记忆分层。开启后 notes/lessons/channel/task/topic
# 的批量注入改为分层预算：L0 常驻合同、L1 每次唤醒工作集 ≤2K token、L2 每个
# 来源 top-3 条 ×300 token 并带路径/命令指针、L3 归档只给指针；零相关命中时
# 只保留知识索引与检索命令。默认关闭（保守上线），关闭即恢复 v1.86 的批量注入。
JIT_MEMORY_TIERS = _env("ANVIL_JIT_MEMORY_TIERS", "0") == "1"
MEMORY_L1_TOKEN_BUDGET = int(
    _env("ANVIL_MEMORY_L1_TOKEN_BUDGET", "2000"))
MEMORY_L2_MAX_ITEMS = int(_env("ANVIL_MEMORY_L2_MAX_ITEMS", "3"))
MEMORY_L2_ITEM_TOKEN_BUDGET = int(
    _env("ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET", "300"))
# #378：Loop 摘要接力。每个物理 Slice 仍使用独立的 Native Session（跨 Cycle 不共享
# 完整会话）；开启后，下一 Cycle 的冷 CIC 只注入上一 Cycle **同一 Logical Step** 的
# 摘要与证据指针（≤500 token），避免每个 Cycle 重新冷启动，又避免整段会话平方增长。
# 默认关闭（保守上线），关闭即恢复 v1.86 的纯冷启动行为。
LOOP_CARRY_SUMMARY = _env("ANVIL_LOOP_CARRY_SUMMARY", "0") == "1"
LOOP_CARRY_SUMMARY_MAX_TOKENS = int(
    _env("ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS", "500"))
# 恢复会话 handoff 预算：按最新事件反向选取，条目与总字符双上限。
CONTEXT_HANDOFF_MAX_ITEMS = max(
    1, int(_env("ANVIL_CONTEXT_HANDOFF_MAX_ITEMS", "10")))
CONTEXT_HANDOFF_MAX_CHARS = max(
    120, int(_env("ANVIL_CONTEXT_HANDOFF_MAX_CHARS", "2000")))
# v1.88.0 #481: accepts_task dual path removed; final review is unified as
# independent verifier acceptance -> human final review.
# #337/#484: pinned snapshot read path. Every run resolves and records one
# published snapshot at creation and fails closed if it is missing or its
# digest does not match. Default on in v1.88.0; set ANVIL_ROLE_SNAPSHOT_PINNING=0
# only as a rollback switch. Existing unpinned records are migration-only.
ROLE_SNAPSHOT_PINNING_ENABLED = _env(
    "ANVIL_ROLE_SNAPSHOT_PINNING", "1") == "1"
# #345: a published snapshot stores a bounded retrieval index of the Role's
# notes and the shared lessons visible to it. The cap keeps snapshot storage
# bounded on very large knowledge bases; rows are ordered deterministically and
# the manifest records whether the index was truncated.
ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS = int(
    _env("ANVIL_ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS", "5000"))
# #344: published snapshots younger than this retention window are never
# collected, even with no live reference. Explicit operator GC only; there is
# no automatic destructive sweep.
ROLE_SNAPSHOT_GC_RETENTION_DAYS = int(
    _env("ANVIL_ROLE_SNAPSHOT_GC_RETENTION_DAYS", "30"))
# #337 per-run materialized snapshot homes are disposable; terminal runs older
# than this window are swept by the daily reconcile phase so storage stays
# bounded. A pinned run home can be re-materialized from its snapshot on demand.
ROLE_RUN_HOME_RETENTION_HOURS = int(
    _env("ANVIL_ROLE_RUN_HOME_RETENTION_HOURS", "24"))
MEMORY_PRINCIPLES_MAX_CHARS = int(
    _env("ANVIL_MEMORY_PRINCIPLES_MAX_CHARS", "2048"))

# Runtime definitions (design §2.6 存储分层)：
#   - 内置（随包分发）：backend/anvil/runtimes/*.yaml
#   - 用户自定义/覆盖：%APPDATA%/Anvil/runtimes/（macOS 用 ~/.config/Anvil/runtimes/）
def _package_runtimes_dir() -> Path:
    if getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS) / "anvil" / "runtimes"
    return Path(__file__).resolve().parent / "runtimes"


PACKAGE_RUNTIMES_DIR = _package_runtimes_dir()


def _default_user_runtimes_dir() -> Path:
    if _platform.system() == "Windows":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / "Anvil" / "runtimes"
    return Path("~/.config/Anvil/runtimes").expanduser()


USER_RUNTIMES_DIR = Path(_env("ANVIL_USER_RUNTIMES_DIR", str(_default_user_runtimes_dir()))).expanduser()

# M1 first-class runtime (design: "先只支持最常用的一个").
DEFAULT_RUNTIME = _env("ANVIL_DEFAULT_RUNTIME", "claude-code")

HOST = _env("ANVIL_HOST", "127.0.0.1")
PORT = int(_env("ANVIL_PORT", "7317"))

# 鉴权轻校验 token（P3#13）：设置后要求 X-Anvil-Session 匹配；留空则仅要求存在头（M1）。
AUTH_TOKEN = _env("ANVIL_AUTH_TOKEN", "")
AUTH_TOKEN_FILE = Path(
    _env("ANVIL_AUTH_TOKEN_FILE", str(DATA_DIR / "auth-token"))).expanduser()
_WEAK_AUTH_TOKENS = {"anvil", "anvil-web", "test", "password", "token"}


def resolve_auth_token(path: Path | None = None) -> str:
    """解析人类共享 token；未配置时生成安装级随机 secret（0600）。

    Agent 子进程的环境会在 daemon/平台层被剥离该 token，不能用它冒充 human。
    """
    import secrets

    explicit = str(AUTH_TOKEN or "").strip()
    if explicit:
        if explicit.lower() in _WEAK_AUTH_TOKENS or len(explicit) < 16:
            raise RuntimeError(
                "ANVIL_AUTH_TOKEN is too weak; use at least 16 random characters")
        return explicit
    token_path = Path(
        path or os.environ.get("ANVIL_AUTH_TOKEN_FILE") or (DATA_DIR / "auth-token"))
    try:
        existing = token_path.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing and existing.lower() not in _WEAK_AUTH_TOKENS and len(existing) >= 16:
        try:
            token_path.chmod(0o600)
        except OSError:
            pass
        return existing
    token = secrets.token_urlsafe(32)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(token + "\n", encoding="utf-8")
    try:
        token_path.chmod(0o600)
    except OSError:
        pass
    return token


def ensure_dirs() -> None:
    for d in (DATA_DIR, USER_RUNTIMES_DIR, AGENTS_DIR, REPOS_DIR,
              TASK_WORKSPACES_DIR, KNOWLEDGE_REPOS_DIR, CHANNELS_DIR,
              ROLE_EVAL_DIR, RUNTIME_PROPOSALS_DIR, ROLE_IMPORTS_DIR,
              SANDBOX_INSTANCES_DIR, SANDBOX_JOBS_DIR, SANDBOX_PROBES_DIR,
              SQLITE_PATH.parent):
        d.mkdir(parents=True, exist_ok=True)
    # 日志目录不可写时由 setup_logging 回退到 DATA_DIR/log，不能阻断服务启动。
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
