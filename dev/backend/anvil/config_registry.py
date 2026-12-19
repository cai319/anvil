"""Single typed configuration and feature-flag registry.

Every runtime configuration value (``ANVIL_*`` environment variable) and every
feature switch exposed on the tooling page is declared here with:

* ``owner``    – the domain/team accountable for the setting;
* ``scope``    – ``process`` (startup env), ``runtime`` (hot-toggleable feature
                 flag), ``agent`` (injected into role subprocesses), or ``test``;
* ``default``  – typed default for the interactive profile;
* ``consumer`` – module that reads / owns the behaviour;
* ``test``     – test file that protects the default and behaviour.

Profiles (``interactive`` / ``autonomous`` / ``ci``) override defaults for a
selected environment variable set. Precedence is always: explicit environment
variable > profile override > registry default. Unknown, removed or malformed
keys fail closed in :func:`validate_env` (called at server startup).

The generated operator reference lives in ``docs/CONFIG.md``; regenerate with::

    python dev/scripts/gen_config_docs.py
"""
from __future__ import annotations

import difflib
import json
import os
from dataclasses import dataclass, field
from typing import Any, Mapping

PROFILE_INTERACTIVE = "interactive"
PROFILE_AUTONOMOUS = "autonomous"
PROFILE_CI = "ci"
PROFILE_ENV = "ANVIL_PROFILE"


class ConfigValidationError(RuntimeError):
    """Unknown, removed, or malformed configuration input."""

    def __init__(self, problems: list[str] | tuple[str, ...]):
        self.problems = tuple(problems)
        super().__init__("invalid configuration:\n- " + "\n- ".join(self.problems))


@dataclass(frozen=True)
class FeatureMeta:
    key: str
    title: str
    summary: str
    description: str
    category: str


@dataclass(frozen=True)
class ConfigEntry:
    key: str
    env: str | None
    attr: str
    kind: str
    default: Any
    owner: str
    scope: str
    consumer: str
    test: str
    summary: str
    choices: tuple[str, ...] = ()
    feature: FeatureMeta | None = None

    @property
    def name(self) -> str:
        return self.key

    @property
    def flag_key(self) -> str | None:
        return self.feature.key if self.feature else None

    @property
    def is_feature_flag(self) -> bool:
        return self.feature is not None


@dataclass(frozen=True)
class RemovedEntry:
    env: str
    attr: str
    migration: str


def _e(key: str, env: str, attr: str, kind: str, default: Any, *, choices: tuple[str, ...] = (),
       owner: str, scope: str, consumer: str, test: str, summary: str) -> ConfigEntry:
    return ConfigEntry(
        key=key, env=env, attr=attr, kind=kind, default=default,
        owner=owner, scope=scope, consumer=consumer, test=test,
        summary=summary, choices=choices, feature=None)


def _f(env: str, attr: str, kind: str, default: Any, feature: FeatureMeta, *,
       owner: str, scope: str, consumer: str, test: str, summary: str,
       choices: tuple[str, ...] = ()) -> ConfigEntry:
    return ConfigEntry(
        key=feature.key, env=env, attr=attr, kind=kind, default=default,
        owner=owner, scope=scope, consumer=consumer, test=test,
        summary=summary, choices=choices, feature=feature)


ENTRIES: tuple[ConfigEntry, ...] = (
    _e('ANVIL_DATA_DIR', 'ANVIL_DATA_DIR', 'DATA_DIR', 'path', '<ROOT_DIR>/../data', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='Runtime data root. Defaults to <aliceAgent>/data (sibling of dev/ and design.md).'),
    _e('ANVIL_SQLITE_PATH', 'ANVIL_SQLITE_PATH', 'SQLITE_PATH', 'path', '<DATA_DIR>/anvil.db', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='sqlite path'),
    _e('ANVIL_LOG_DIR', 'ANVIL_LOG_DIR', 'LOG_DIR', 'path', '<default-log-dir>', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='运行日志：默认项目根 log/，Windows 源码模式即 <项目根>\\log\\anvil.log。'),
    _e('ANVIL_LOG_LEVEL', 'ANVIL_LOG_LEVEL', 'LOG_LEVEL', 'choice', 'INFO', choices=('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='log level'),
    _e('ANVIL_LOG_MAX_BYTES', 'ANVIL_LOG_MAX_BYTES', 'LOG_MAX_BYTES', 'int', 20971520, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='log max bytes'),
    _e('ANVIL_LOG_BACKUPS', 'ANVIL_LOG_BACKUPS', 'LOG_BACKUPS', 'int', 10, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='log backups'),
    _e('ANVIL_AGENTS_DIR', 'ANVIL_AGENTS_DIR', 'AGENTS_DIR', 'path', '<DATA_DIR>/agents', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='agents dir'),
    _e('ANVIL_REPOS_DIR', 'ANVIL_REPOS_DIR', 'REPOS_DIR', 'path', '<DATA_DIR>/repos', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='repos dir'),
    _e('ANVIL_TASK_WORKSPACES_DIR', 'ANVIL_TASK_WORKSPACES_DIR', 'TASK_WORKSPACES_DIR', 'path', '<DATA_DIR>/task-workspaces', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='任务数据存储（与知识库完全分开）。task_workspaces 表 + 每任务目录。'),
    _e('ANVIL_ORCHESTRATOR_MAX_RUN_LOCKS', 'ANVIL_ORCHESTRATOR_MAX_RUN_LOCKS', 'ORCHESTRATOR_MAX_RUN_LOCKS', 'int', 2048, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='P2-3 内存边界：per-run 锁表与 daemon 角色表的上限。锁表按引用计数淘汰， 角色表只淘汰已死亡且空闲的条目；超出上限时保留正在执行的条目。'),
    _e('ANVIL_DAEMON_ROLE_TABLE_MAX', 'ANVIL_DAEMON_ROLE_TABLE_MAX', 'DAEMON_ROLE_TABLE_MAX', 'int', 256, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='daemon role table max'),
    _e('ANVIL_KNOWLEDGE_REPOS_DIR', 'ANVIL_KNOWLEDGE_REPOS_DIR', 'KNOWLEDGE_REPOS_DIR', 'path', '<DATA_DIR>/knowledge-repos', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='主题知识库（跨任务）与 Channel 知识库的文件根目录。'),
    _e('ANVIL_CHANNELS_DIR', 'ANVIL_CHANNELS_DIR', 'CHANNELS_DIR', 'path', '<DATA_DIR>/channels', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='channels dir'),
    _e('ANVIL_ROLE_EVAL_DIR', 'ANVIL_ROLE_EVAL_DIR', 'ROLE_EVAL_DIR', 'path', '<DATA_DIR>/eval', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='v1.50：隐藏回放集 / 运行时提案 / 导入隔离目录。'),
    _e('ANVIL_RUNTIME_PROPOSALS_DIR', 'ANVIL_RUNTIME_PROPOSALS_DIR', 'RUNTIME_PROPOSALS_DIR', 'path', '<DATA_DIR>/runtime-proposals', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='runtime proposals dir'),
    _e('ANVIL_ROLE_IMPORTS_DIR', 'ANVIL_ROLE_IMPORTS_DIR', 'ROLE_IMPORTS_DIR', 'path', '<DATA_DIR>/imports', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='role imports dir'),
    _e('ANVIL_GRAPH_DB_PATH', 'ANVIL_GRAPH_DB_PATH', 'GRAPH_DB_PATH', 'path', '<DATA_DIR>/anvil-graph.db', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='LangGraph 检查点独立文件（与 anvil.db 隔离，见 graph/__init__.py）。'),
    _e('ANVIL_SCHEDULER_INTERVAL', 'ANVIL_SCHEDULER_INTERVAL', 'SCHEDULER_INTERVAL', 'float', 5.0, choices=(), owner='scheduler', scope='process', consumer='anvil.scheduler', test='tests/test_config_registry.py', summary='后台调度器间隔（秒，design §6.1「每 5 秒扫描」）。'),
    _e('ANVIL_SCHEDULER_DISPATCH_MODE', 'ANVIL_SCHEDULER_DISPATCH_MODE', 'SCHEDULER_DISPATCH_MODE', 'choice', 'plan', choices=('plan', 'shadow', 'legacy'), owner='scheduler', scope='process', consumer='anvil.services.dispatch_plan', test='tests/test_dispatch_plan.py', summary='#478：调度内核模式。plan=只读计划+单事务提交（默认）；shadow=旧调度实际执行并记录新旧决策差异；legacy=回退旧内联调度（回滚）。'),
    _f('ANVIL_SCHEDULER_PLAN_COMMIT', 'SCHEDULER_PLAN_COMMIT_ENABLED', 'bool', True, FeatureMeta(key='scheduler_plan_commit', title='调度 plan→commit 内核（v1.88.0）', summary='默认走只读 dispatch plan + 单事务 commit；关闭回退旧内联调度（回滚）。', description='开启（默认，v1.88.0 #478）：调度器构建只读 DispatchPlan 并在单个事务/savepoint 中 CAS 领取 Slice、获取 lease/fence、创建 run；重放/并发提交幂等。关闭（ANVIL_SCHEDULER_PLAN_COMMIT=0 或本开关）：回退到旧的内联逐步调度路径，仅用于回滚排障。ANVIL_SCHEDULER_DISPATCH_MODE=plan|shadow|legacy 仍为进程级模式（shadow 记录新旧差异，legacy 等价旧路径），保留一个 release。', category='rollback'), owner='scheduler', scope='runtime', consumer='anvil.services.features', test='tests/test_rollback_flags.py', summary='#478：plan→commit 调度内核布尔回滚开关；置 0 回退到旧内联调度（保留一个 release）。'),
    _e('ANVIL_SSE_QUEUE_MAX', 'ANVIL_SSE_QUEUE_MAX', 'SSE_QUEUE_MAX_SIZE', 'int', 256, choices=(), owner='scheduler', scope='process', consumer='anvil.scheduler', test='tests/test_config_registry.py', summary='SSE 事件驱动（v1.70 P1-4 / #156）：每订阅有界队列；tick 仅在状态变化时发布， 空闲时按该间隔兜底发布一次，兼容仍在按 tick 刷新的客户端。'),
    _e('ANVIL_SSE_TICK_FALLBACK', 'ANVIL_SSE_TICK_FALLBACK', 'SSE_TICK_FALLBACK_SECONDS', 'float', 30.0, choices=(), owner='scheduler', scope='process', consumer='anvil.scheduler', test='tests/test_config_registry.py', summary='sse tick fallback seconds'),
    _e('ANVIL_SCHEDULER_PHASE_WARN_MS', 'ANVIL_SCHEDULER_PHASE_WARN_MS', 'SCHEDULER_PHASE_WARN_MS', 'float', 500.0, choices=(), owner='scheduler', scope='process', consumer='anvil.scheduler', test='tests/test_config_registry.py', summary='v1.70 M0 可观测性：单个调度 phase 超过该毫秒数时写 warning；0 关闭告警。'),
    _e('ANVIL_SCHEDULER_TICK_WARN_MS', 'ANVIL_SCHEDULER_TICK_WARN_MS', 'SCHEDULER_TICK_WARN_MS', 'float', 0.0, choices=(), owner='scheduler', scope='process', consumer='anvil.scheduler', test='tests/test_config_registry.py', summary='#451: 总 tick 超过该毫秒数时写 warning；0 关闭告警（总耗时仍记录在 last_tick_ms）。'),
    _e('ANVIL_SLO_SCHEDULER_PHASE_P95_MS', 'ANVIL_SLO_SCHEDULER_PHASE_P95_MS', 'SLO_SCHEDULER_PHASE_P95_MS', 'float', 500.0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='调度 phase p95 耗时告警阈值（毫秒，#491）。'),
    _e('ANVIL_SLO_SCHEDULER_PHASE_FAILURES_MAX', 'ANVIL_SLO_SCHEDULER_PHASE_FAILURES_MAX', 'SLO_SCHEDULER_PHASE_FAILURES_MAX', 'int', 0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='调度 phase 累计失败数告警阈值（#491）。'),
    _e('ANVIL_SLO_SCHEDULER_TICK_P95_MS', 'ANVIL_SLO_SCHEDULER_TICK_P95_MS', 'SLO_SCHEDULER_TICK_P95_MS', 'float', 5000.0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='调度 tick p95 耗时告警阈值（毫秒，#491）。'),
    _e('ANVIL_SLO_RECOVERY_SUCCESS_RATE_MIN', 'ANVIL_SLO_RECOVERY_SUCCESS_RATE_MIN', 'SLO_RECOVERY_SUCCESS_RATE_MIN', 'float', 0.5, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='恢复成功率最低告警阈值（#491）。'),
    _e('ANVIL_SLO_RECOVERY_MTTR_SECONDS_MAX', 'ANVIL_SLO_RECOVERY_MTTR_SECONDS_MAX', 'SLO_RECOVERY_MTTR_SECONDS_MAX', 'float', 1800.0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='恢复 MTTR 告警上限（秒，#491）。'),
    _e('ANVIL_SLO_LEASE_FENCE_VIOLATIONS_MAX', 'ANVIL_SLO_LEASE_FENCE_VIOLATIONS_MAX', 'SLO_LEASE_FENCE_VIOLATIONS_MAX', 'int', 0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='lease fence/owner 违规告警上限（#491）。'),
    _e('ANVIL_SLO_HUMAN_WAIT_MAX_HOURS', 'ANVIL_SLO_HUMAN_WAIT_MAX_HOURS', 'SLO_HUMAN_WAIT_MAX_HOURS', 'float', 24.0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='开放人工等待最长时长告警阈值（小时，#491）。'),
    _e('ANVIL_SLO_CONTEXT_PACKET_P95_MS', 'ANVIL_SLO_CONTEXT_PACKET_P95_MS', 'SLO_CONTEXT_PACKET_P95_MS', 'float', 500.0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='Context Packet 构建 p95 耗时告警阈值（毫秒，#491）。'),
    _e('ANVIL_SLO_CONTEXT_PACKET_MAX_TOKENS', 'ANVIL_SLO_CONTEXT_PACKET_MAX_TOKENS', 'SLO_CONTEXT_PACKET_MAX_TOKENS', 'int', 32000, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='Context Packet 平均 token 告警上限（#491）。'),
    _e('ANVIL_SLO_QUEUE_MAX_DEPTH', 'ANVIL_SLO_QUEUE_MAX_DEPTH', 'SLO_QUEUE_MAX_DEPTH', 'int', 100, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='投递队列深度告警上限（#491）。'),
    _e('ANVIL_SLO_QUEUE_MAX_WAIT_SECONDS', 'ANVIL_SLO_QUEUE_MAX_WAIT_SECONDS', 'SLO_QUEUE_MAX_WAIT_SECONDS', 'float', 300.0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='队列最长等待秒数告警阈值（#491）。'),
    _e('ANVIL_SLO_FRONTEND_ERROR_RATE_MAX', 'ANVIL_SLO_FRONTEND_ERROR_RATE_MAX', 'SLO_FRONTEND_ERROR_RATE_MAX', 'float', 0.05, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='前端请求链路错误率告警上限（#491）。'),
    _e('ANVIL_SLO_FRONTEND_P95_MS', 'ANVIL_SLO_FRONTEND_P95_MS', 'SLO_FRONTEND_P95_MS', 'float', 1000.0, choices=(), owner='platform', scope='process', consumer='anvil.slo_metrics', test='tests/test_slo_metrics.py', summary='前端请求链路 p95 耗时告警阈值（毫秒，#491）。'),
    _e('ANVIL_SCHEDULER_SLOW_PHASE_INTERVAL', 'ANVIL_SCHEDULER_SLOW_PHASE_INTERVAL', 'SCHEDULER_SLOW_PHASE_INTERVAL', 'float', 15.0, choices=(), owner='scheduler', scope='process', consumer='anvil.scheduler', test='tests/test_config_registry.py', summary='低频治理/对账 phase 的节奏（秒）；monitor 与 created-run pump 不受限，仍每 tick 运行。'),
    _e('ANVIL_SLOW_SQL_MS', 'ANVIL_SLOW_SQL_MS', 'SLOW_SQL_MS', 'float', 0.0, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='慢 SQL 诊断开关（dev-only，默认关闭）：> 0 时记录超过该毫秒数的语句。'),
    _e('ANVIL_SQLITE_SYNC', 'ANVIL_SQLITE_SYNC', 'SQLITE_SYNC', 'choice', 'NORMAL', choices=('OFF', 'NORMAL', 'FULL', 'EXTRA'), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='v1.70 P1-1 连接级 PRAGMA（#151）。WAL + NORMAL 在崩溃时可能丢最后一个事务， 但不损坏数据库；需要更强持久性时设 ANVIL_SQLITE_SYNC=FULL 换回每次 commit fsync。'),
    _e('ANVIL_SQLITE_CACHE_SIZE', 'ANVIL_SQLITE_CACHE_SIZE', 'SQLITE_CACHE_SIZE', 'int', -2000, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='#446 内存边界：请求连接走进程级有界连接池（默认 8 条），每条连接的小页缓存 与 mmap 默认收紧，避免并发请求把 RSS 放大到 GB 级。负数表示 KiB （-2000 ≈ 2 MiB 页缓存）；回滚旧行为可设 ANVIL_SQLITE_CACHE_SIZE=-20000 与 ANVIL_SQLITE_MMAP_SIZE=268435456。'),
    _e('ANVIL_SQLITE_MMAP_SIZE', 'ANVIL_SQLITE_MMAP_SIZE', 'SQLITE_MMAP_SIZE', 'int', 0, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='内存映射上限（字节）；0 关闭。只在文件库上设置。'),
    _f('ANVIL_DB_POOL', 'DB_POOL_ENABLED', 'bool', True, FeatureMeta(key='db_pool', title='SQLite 连接池（v1.87.5）', summary='请求连接默认复用进程级有界连接池；关闭回滚为逐连接直开。', description='开启（默认）：请求连接经进程级有界连接池租约复用，默认 8 连接、2 MiB 页缓存、无 mmap，降低并发读的 RSS 放大。关闭：回滚到每个请求新建/关闭 SQLite 连接（ANVIL_DB_POOL=0 等价），仅用于排障。', category='rollback'), owner='platform', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='#446 进程级连接池上限与等待超时；ANVIL_DB_POOL=0 可回滚为逐连接直开。'),
    _e('ANVIL_DB_POOL_SIZE', 'ANVIL_DB_POOL_SIZE', 'DB_POOL_SIZE', 'int', 8, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='（Windows 默认 16，其他平台 8）'),
    _e('ANVIL_DB_POOL_TIMEOUT_SECONDS', 'ANVIL_DB_POOL_TIMEOUT_SECONDS', 'DB_POOL_TIMEOUT_SECONDS', 'float', 2.0, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='db pool timeout seconds'),
    _e('ANVIL_RUN_TIMEOUT', 'ANVIL_RUN_TIMEOUT', 'RUN_TIMEOUT_SECONDS', 'float', 600.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='运行超时（秒）：monitor 对超过此时长仍 running 的 run 终止并标 failed（防 agent 卡死）。'),
    _e('ANVIL_LEASE_TTL', 'ANVIL_LEASE_TTL', 'LEASE_TTL_SECONDS', 'float', 600.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='资源租约：默认与 run 超时对齐；持有者需在到期前续租。'),
    _e('ANVIL_WORKSPACE_LEASE_WAIT', 'ANVIL_WORKSPACE_LEASE_WAIT', 'WORKSPACE_LEASE_WAIT_SECONDS', 'float', 600.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='任务工作区单写租约：另一个角色的回合占用工作区时，本角色最多等待多久 再放弃本次投递（租约本身由各角色进程在回合结束时释放）。'),
    _e('ANVIL_WORKFLOW_LOCK_TTL', 'ANVIL_WORKFLOW_LOCK_TTL', 'WORKFLOW_LOCK_TTL_SECONDS', 'float', 120.0, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='workflow 生命周期锁：task 级互斥，覆盖 advance/apply/finalize/create 等跨进程写路径。'),
    _e('ANVIL_WORKFLOW_LOCK_WARN_MS', 'ANVIL_WORKFLOW_LOCK_WARN_MS', 'WORKFLOW_LOCK_WARN_MS', 'float', 0.0, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='v1.70 P1-6 / #162：生命周期临界区超过该毫秒数时写 warning；0 关闭告警。'),
    _e('ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE', 'ANVIL_WORKFLOW_LOCK_PREPARE_OUTSIDE', 'WORKFLOW_LOCK_PREPARE_OUTSIDE', 'bool', True, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='v1.70 P1-6 / #162：把只读准备（git/文件系统校验等）移到全局锁外执行。 置 0 回到旧的“锁内校验+写”路径，用于回退与前后对比基准。'),
    _e('ANVIL_WORKFLOW_LOCK_SCOPE', 'ANVIL_WORKFLOW_LOCK_SCOPE', 'WORKFLOW_LOCK_SCOPE', 'choice', 'task', choices=('task', 'global'), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='#186/#187：生命周期锁的进程内作用域。task = 按 task_id 分桶，无关任务可并行， 跨进程 per-task DB lease 不变（v1.71 默认）；global = 单个进程级锁 （v1.70 行为，保留一个 release 作为显式回退）。'),
    _e('ANVIL_REVISION_DRAFT_TTL_HOURS', 'ANVIL_REVISION_DRAFT_TTL_HOURS', 'REVISION_DRAFT_TTL_HOURS', 'float', 168.0, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='修订草案无主/过期清理（小时）；0 表示只清理 base workflow 失效的草案。'),
    _e('ANVIL_UTILITY_TIMEOUT', 'ANVIL_UTILITY_TIMEOUT', 'UTILITY_TIMEOUT_SECONDS', 'float', 120.0, choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='Utility LLM 调用（AI 生成画像/角色）经默认 CLI 运行时执行；同步请求的超时（秒）。'),
    _e('ANVIL_UTILITY_EFFORT', 'ANVIL_UTILITY_EFFORT', 'UTILITY_EFFORT', 'str', 'low', choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='一次性辅助调用的思考强度 / 模型 / 单次预算（美元）。保守默认：low effort， 不覆盖模型，不设预算（<=0 表示不传 --max-budget-usd）。'),
    _e('ANVIL_UTILITY_MODEL', 'ANVIL_UTILITY_MODEL', 'UTILITY_MODEL', 'str', '', choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='utility model'),
    _e('ANVIL_UTILITY_MAX_BUDGET_USD', 'ANVIL_UTILITY_MAX_BUDGET_USD', 'UTILITY_MAX_BUDGET_USD', 'float', 0.0, choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='utility max budget usd'),
    _e('ANVIL_ISSUE_TRACKER_TIMEOUT', 'ANVIL_ISSUE_TRACKER_TIMEOUT', 'ISSUE_TRACKER_TIMEOUT_SECONDS', 'float', 30.0, choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='问题板 → 外部问题跟踪服务器。测试只发空 list，给较短超时；正式提交可能批量较大。 connect 单独限制：DNS/TCP 建连慢时不必耗掉整个读超时，报错也能区分阶段。'),
    _e('ANVIL_ISSUE_TRACKER_TEST_TIMEOUT', 'ANVIL_ISSUE_TRACKER_TEST_TIMEOUT', 'ISSUE_TRACKER_TEST_TIMEOUT_SECONDS', 'float', 10.0, choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='issue tracker test timeout seconds'),
    _e('ANVIL_ISSUE_TRACKER_CONNECT_TIMEOUT', 'ANVIL_ISSUE_TRACKER_CONNECT_TIMEOUT', 'ISSUE_TRACKER_CONNECT_TIMEOUT_SECONDS', 'float', 5.0, choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='issue tracker connect timeout seconds'),
    _e('ANVIL_ISSUE_TRACKER_FIELD_MAX_CHARS', 'ANVIL_ISSUE_TRACKER_FIELD_MAX_CHARS', 'ISSUE_TRACKER_FIELD_MAX_CHARS', 'int', 512, choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='外部字段（除 description_md）压缩：超过 512 字符时用 LLM 精简；失败则本地截断兜底。 对端 DB 的 string 字段上限按 512 处理，留足安全余量。'),
    _e('ANVIL_ISSUE_TRACKER_COMPACT_TIMEOUT', 'ANVIL_ISSUE_TRACKER_COMPACT_TIMEOUT', 'ISSUE_TRACKER_COMPACT_TIMEOUT_SECONDS', 'float', 60.0, choices=(), owner='tooling', scope='process', consumer='anvil.services.issue_tracker', test='tests/test_config_registry.py', summary='issue tracker compact timeout seconds'),
    _e('ANVIL_PERSISTENT_RUNTIME', 'ANVIL_PERSISTENT_RUNTIME', 'PERSISTENT_RUNTIME', 'choice', 'auto', choices=('auto', '1', '0'), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='常驻角色运行时（persistent daemon）：默认随生产服务启用；测试环境（create_app 未开 scheduler）不启用，保持 one-shot 假进程路径可测。'),
    _e('ANVIL_IDLE_RELEASE_MINUTES', 'ANVIL_IDLE_RELEASE_MINUTES', 'ROLE_IDLE_RELEASE_MINUTES', 'float', 15.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='role idle release minutes'),
    _e('ANVIL_RESET_SESSION_ON_FAILURE', 'ANVIL_RESET_SESSION_ON_FAILURE', 'RESET_SESSION_ON_FAILURE', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='角色进程非零退出后，下一次唤醒是否丢弃旧 session 上下文新建会话。'),
    _e('ANVIL_RESUME_FALLBACK_MAX_ATTEMPTS', 'ANVIL_RESUME_FALLBACK_MAX_ATTEMPTS', 'RESUME_FALLBACK_MAX_ATTEMPTS', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='`--resume` 的目标会话在磁盘上不存在（No conversation found with session ID）： 同一 run 清会话 + CIC 后自动重投，超过该次数判 failed/resume_unavailable。'),
    _e('ANVIL_CLARIFY_ORPHAN_RECOVERY', 'ANVIL_CLARIFY_ORPHAN_RECOVERY', 'CLARIFY_ORPHAN_RECOVERY_ENABLED', 'bool', True, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='孤立 suspended/idle 的 clarify run（进程已退出但任务仍 in_progress）自动恢复。'),
    _e('ANVIL_CLARIFY_ORPHAN_SECONDS', 'ANVIL_CLARIFY_ORPHAN_SECONDS', 'CLARIFY_ORPHAN_SECONDS', 'float', 90.0, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='挂起多久后才视为孤儿；太小会把正常的 turn 间空闲误判为故障。'),
    _e('ANVIL_ROLE_TOKEN_DAYS', 'ANVIL_ROLE_TOKEN_DAYS', 'ROLE_SESSION_TOKEN_DAYS', 'int', 30, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='role session token days'),
    _e('ANVIL_SANDBOX', 'ANVIL_SANDBOX', 'SANDBOX_MODE', 'choice', 'enforce', choices=('enforce', 'host-unsafe'), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='---- v1.60 执行沙箱 --------------------------------------------------------- enforce：按平台首选后端（macOS Seatbelt / Windows 命名 Job）；host-unsafe：显式关闭沙箱。'),
    _f('ANVIL_SANDBOX_ENABLED', 'SANDBOX_ENABLED', 'bool', True, FeatureMeta(key='sandbox', title='执行沙箱', summary='角色执行与 PoC 运行使用 OS 级沙箱边界。', description='开启后：角色进程经平台沙箱启动（macOS Seatbelt / Windows 命名 Job），工作区写范围、资源上限与 Anvil 秘密读拒绝生效；严格档缺失时阻止 PoC/动态验证。关闭后：退回宿主直跑（等同 host-unsafe），安全边界消失；仅用于排障。环境变量 ANVIL_SANDBOX=host-unsafe 优先于本开关。', category='security'), owner='sandbox', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='sandbox enabled'),
    _e('ANVIL_SANDBOX_STANDARD_TIMEOUT', 'ANVIL_SANDBOX_STANDARD_TIMEOUT', 'SANDBOX_STANDARD_TIMEOUT', 'float', 3600.0, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox standard timeout'),
    _e('ANVIL_SANDBOX_STANDARD_RSS_MIB', 'ANVIL_SANDBOX_STANDARD_RSS_MIB', 'SANDBOX_STANDARD_RSS_MIB', 'int', 4096, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox standard rss mib'),
    _e('ANVIL_SANDBOX_STANDARD_PIDS', 'ANVIL_SANDBOX_STANDARD_PIDS', 'SANDBOX_STANDARD_PIDS', 'int', 256, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox standard pids'),
    _e('ANVIL_SANDBOX_STANDARD_DISK_MIB', 'ANVIL_SANDBOX_STANDARD_DISK_MIB', 'SANDBOX_STANDARD_DISK_MIB', 'int', 20480, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox standard disk mib'),
    _e('ANVIL_SANDBOX_IMAGE', 'ANVIL_SANDBOX_IMAGE', 'SANDBOX_IMAGE', 'str', 'anvil-toolchain:1.81.0', choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox image'),
    _e('ANVIL_SANDBOX_JOB_POLL_SECONDS', 'ANVIL_SANDBOX_JOB_POLL_SECONDS', 'SANDBOX_JOB_POLL_SECONDS', 'float', 2.0, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox job poll seconds'),
    _e('ANVIL_SANDBOX_SAMPLE_INTERVAL_SECONDS', 'ANVIL_SANDBOX_SAMPLE_INTERVAL_SECONDS', 'SANDBOX_SAMPLE_INTERVAL_SECONDS', 'float', 20.0, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='资源 supervisor 采样节奏：每 tick 只采样一次进程表，15–30s 降低空闲 fork/ps 开销。'),
    _e('ANVIL_WSL_DISTRO', 'ANVIL_WSL_DISTRO', 'SANDBOX_WSL_DISTRO', 'str', None, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox wsl distro'),
    _e('ANVIL_SANDBOX_STRIP_ENV', 'ANVIL_SANDBOX_STRIP_ENV', 'SANDBOX_STRIP_ENV', 'csv_str', (), choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='追加剥离子 CLI 环境的宿主标记（逗号/空白分隔）；内置 Claude/Codex 清单见 sandbox/env.py 的 HOST_SESSION_ENV。'),
    _e('ANVIL_SANDBOX_JOB_RETENTION_DAYS', 'ANVIL_SANDBOX_JOB_RETENTION_DAYS', 'SANDBOX_JOB_RETENTION_DAYS', 'int', 180, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox job retention days'),
    _e('ANVIL_SANDBOX_INSTANCE_RETENTION_DAYS', 'ANVIL_SANDBOX_INSTANCE_RETENTION_DAYS', 'SANDBOX_INSTANCE_RETENTION_DAYS', 'int', 7, choices=(), owner='sandbox', scope='process', consumer='anvil.services.sandbox', test='tests/test_config_registry.py', summary='sandbox instance retention days'),
    _e('ANVIL_DEFAULT_PERMISSION_MODE', 'ANVIL_DEFAULT_PERMISSION_MODE', 'DEFAULT_PERMISSION_MODE', 'str', 'bypassPermissions', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='角色未显式配置 permission_mode 时的默认值。本地单用户环境用 bypassPermissions； --print 模式下没有交互授权通道，default 会让 agent 停在「等待授权」。'),
    _e('ANVIL_CIC_THRESHOLD_TOKENS', 'ANVIL_CIC_THRESHOLD_TOKENS', 'CIC_THRESHOLD_TOKENS', 'int', 0, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='CIC（Constructed Initial Context）：空闲释放后若会话上下文超过阈值，不再 --resume， 而是新建会话并注入 5 块构造上下文（MEMORY 头/最近消息/最近动作/唤醒）。 0 = 自动：按模型上下文窗口 × CIC_RESET_RATIO；>0 = 绝对阈值覆盖。'),
    _e('ANVIL_CIC_COLD_BUDGET_CHARS', 'ANVIL_CIC_COLD_BUDGET_CHARS', 'CIC_COLD_BUDGET_CHARS', 'int', 32000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='冷唤醒 CIC 首屏字符预算（Raft 借鉴：只注入有限摘要，其余走拉模式）。'),
    _e('ANVIL_CIC_RESET_RATIO', 'ANVIL_CIC_RESET_RATIO', 'CIC_RESET_RATIO', 'float', 0.8, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='cic reset ratio'),
    _e('ANVIL_CLAUDE_AUTO_COMPACT_WINDOW', 'ANVIL_CLAUDE_AUTO_COMPACT_WINDOW', 'CLAUDE_AUTO_COMPACT_WINDOW', 'int', 200000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='#362：Claude Code 原生 auto-compact。网关 [1m] 别名按 200K 预算处理时，同时 告知运行时不要按 1M 撑大会话；窗口下限由 context_window_policy 钳制到 150K。'),
    _e('ANVIL_CLAUDE_DISABLE_1M_CONTEXT', 'ANVIL_CLAUDE_DISABLE_1M_CONTEXT', 'CLAUDE_DISABLE_1M_CONTEXT', 'bool', True, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='claude disable 1m context'),
    _e('ANVIL_DEFAULT_CONTEXT_WINDOW', 'ANVIL_DEFAULT_CONTEXT_WINDOW', 'DEFAULT_CONTEXT_WINDOW', 'int', 200000, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='模型上下文窗口：优先 ANVIL_MODEL_CONTEXT_WINDOWS（JSON: {"model-id": 1000000}）， 否则按模型名中的 1m/200k/128k 推断，最后退回默认值。'),
    _e('ANVIL_CONTEXT_WINDOW_FLOOR', 'ANVIL_CONTEXT_WINDOW_FLOOR', 'CONTEXT_WINDOW_FLOOR', 'int', 0, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='全局保守下限：若角色可能路由到更小窗口的模型，用它兜底（0=不设）。'),
    _e('ANVIL_CONTEXT_HINT_RATIO', 'ANVIL_CONTEXT_HINT_RATIO', 'CONTEXT_HINT_RATIO', 'float', 0.5, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='唤醒时向角色提示“上下文将满”的比例；达到该比例时角色可自行决定是否 reset-context。'),
    _e('ANVIL_CONTEXT_HARD_RESET_RATIO', 'ANVIL_CONTEXT_HARD_RESET_RATIO', 'CONTEXT_HARD_RESET_RATIO', 'float', 0.9, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='单轮工具循环内的硬保护：assistant 实测上下文达到该比例时，Anvil 主动终止本次会话， 下次唤醒用 CIC 新会话重投当前 run（0=关闭）。之所以需要它，是因为一次唤醒可以连续 跑几百次工具调用（实测 1 小时 714 次），模型/CLI 的自动压缩只在轮次边界生效， 期间上下文会一路涨到 API 的“prompt is too long”。'),
    _e('ANVIL_CONTEXT_OUTPUT_RESERVE', 'ANVIL_CONTEXT_OUTPUT_RESERVE', 'CONTEXT_OUTPUT_RESERVE_TOKENS', 'int', 32000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='给单次响应预留的 output 额度；API 的上下文上限是 input+max_tokens， 只按窗口算会留下正好一个 max_tokens 的溢出空间。'),
    _e('ANVIL_PAYLOAD_HARD_RESET_CHARS', 'ANVIL_PAYLOAD_HARD_RESET_CHARS', 'PAYLOAD_HARD_RESET_CHARS', 'int', 24000000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='单次 API 请求体上限（按图片/附件 base64 字符数累计估算）。图片/附件不计 token， 可能先撞上 “request too large (max 32mb)”；超过该值时主动换新会话。 0 = 关闭。默认 24MB，给 JSON/文本留 8MB 余量。'),
    _e('ANVIL_PAYLOAD_HINT_CHARS', 'ANVIL_PAYLOAD_HINT_CHARS', 'PAYLOAD_HINT_CHARS', 'int', 8000000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='附件预算提示：达到该字符数时在唤醒提示里提醒角色“不要再携带大图/大文件”， 先固化结论、必要时主动 reset-context。默认 8MB（硬阈值的 1/3）。'),
    _e('ANVIL_CONTEXT_RESET_MAX_RETRIES', 'ANVIL_CONTEXT_RESET_MAX_RETRIES', 'CONTEXT_RESET_MAX_RETRIES', 'int', 3, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='同一 run 因上下文溢出自动换会话的最大次数；超过则交给步骤自动恢复队列 （指数退避重排队，不 @human）。主动水位轮换不计入此预算。'),
    _e('ANVIL_CONTEXT_ROTATION_MAX_CONSECUTIVE', 'ANVIL_CONTEXT_ROTATION_MAX_CONSECUTIVE', 'CONTEXT_ROTATION_MAX_CONSECUTIVE', 'int', 5, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='连续上下文轮换（主动水位/硬阈值）上限：CIC 本身超过硬阈值时防止无限 kill→CIC→spawn。正常轮换不计入失败预算，但连续超过该值转技术性失败。'),
    _e('ANVIL_RUN_DEAD_GRACE_SECONDS', 'ANVIL_RUN_DEAD_GRACE_SECONDS', 'RUN_DEAD_GRACE_SECONDS', 'float', 60.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='常驻进程已死亡但 run 仍卡在 running 的宽限期（秒）后强制转为 suspended， 让步骤看门狗可以续跑/判失败，避免永久占用该角色。'),
    _e('ANVIL_RUN_PHASE_STALL_SECONDS', 'ANVIL_RUN_PHASE_STALL_SECONDS', 'RUN_PHASE_STALL_SECONDS', 'float', 60.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='run 卡在 projecting 的看门狗：编排器在 project→spawn 之间崩溃时，定期重新投递。'),
    _e('ANVIL_BACKUP', 'ANVIL_BACKUP', 'BACKUP_ENABLED', 'bool', True, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='数据库日常备份：启动/调度器每天做一次 SQLite 在线备份，保留最近 N 天。'),
    _e('ANVIL_BACKUP_KEEP_DAYS', 'ANVIL_BACKUP_KEEP_DAYS', 'BACKUP_KEEP_DAYS', 'int', 7, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='backup keep days'),
    _e('ANVIL_BACKUP_CHECK_SECONDS', 'ANVIL_BACKUP_CHECK_SECONDS', 'BACKUP_CHECK_SECONDS', 'float', 3600.0, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='独立备份线程的检查间隔：每日备份幂等（当天已有文件即跳过）， 该间隔只决定跨日边界多久内被发现，不阻塞调度。'),
    _e('ANVIL_BACKGROUND_JOB_WORKERS', 'ANVIL_BACKGROUND_JOB_WORKERS', 'BACKGROUND_JOB_WORKERS', 'int', 2, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='历史保留与孤儿清理（#452）：可配置保留期 + 调度维护 phase。 清理事件/审计/租约/检索事件/终态 checkpoints/工作区/run home/角色日志/沙箱/备份。 #453: unified background jobs (bounded worker pool independent from the HTTP request threadpool). Long / external operations submit here.'),
    _e('ANVIL_BACKGROUND_JOB_MAX_PENDING', 'ANVIL_BACKGROUND_JOB_MAX_PENDING', 'BACKGROUND_JOB_MAX_PENDING', 'int', 64, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='background job max pending'),
    _e('ANVIL_BACKGROUND_JOB_TIMEOUT_SECONDS', 'ANVIL_BACKGROUND_JOB_TIMEOUT_SECONDS', 'BACKGROUND_JOB_TIMEOUT_SECONDS', 'float', 120.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='background job timeout seconds'),
    _e('ANVIL_BACKGROUND_JOB_RETRY_DELAY_SECONDS', 'ANVIL_BACKGROUND_JOB_RETRY_DELAY_SECONDS', 'BACKGROUND_JOB_RETRY_DELAY_SECONDS', 'float', 1.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='Short retry backoff so Windows transient file-handle/Defender locks clear.'),
    _e('ANVIL_WORK_QUEUE_LEASE_SECONDS', 'ANVIL_WORK_QUEUE_LEASE_SECONDS', 'WORK_QUEUE_LEASE_SECONDS', 'float', 60.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.work_queue', test='tests/test_work_queue.py', summary='#487: unified durable work-queue lease/heartbeat TTL for background jobs, run deliveries and wake requests (claim token + fence + lease).'),
    _e('ANVIL_TASK_DELETE_CLEANUP_MAX_ATTEMPTS', 'ANVIL_TASK_DELETE_CLEANUP_MAX_ATTEMPTS', 'TASK_DELETE_CLEANUP_MAX_ATTEMPTS', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='task delete cleanup max attempts'),
    _f('ANVIL_HISTORY_RETENTION', 'HISTORY_RETENTION_ENABLED', 'bool', True, FeatureMeta(key='history_retention', title='历史保留与孤儿清理（v1.87.5）', summary='按保留期清理过期历史、终态队列表/后台作业与孤儿文件。', description='开启（默认）：启动时执行一次幂等孤儿清理，调度维护 phase 按保留期清理 events/audit/leases/检索事件、终态 run_deliveries 与background_jobs、终态 checkpoints 及过期/孤立文件；ADR-0020 经验整合审计/回滚数据和活跃任务事实永远豁免。关闭：不执行自动清理与启动孤儿清理（ANVIL_HISTORY_RETENTION=0 等价），仅用于回滚。', category='rollback'), owner='runtime', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='history retention enabled'),
    _e('ANVIL_HISTORY_RETENTION_INTERVAL_SECONDS', 'ANVIL_HISTORY_RETENTION_INTERVAL_SECONDS', 'HISTORY_RETENTION_INTERVAL_SECONDS', 'float', 3600.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='history retention interval seconds'),
    _e('ANVIL_HISTORY_EVENT_RETENTION_DAYS', 'ANVIL_HISTORY_EVENT_RETENTION_DAYS', 'HISTORY_EVENT_RETENTION_DAYS', 'int', 90, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='history event retention days'),
    _e('ANVIL_HISTORY_AUDIT_RETENTION_DAYS', 'ANVIL_HISTORY_AUDIT_RETENTION_DAYS', 'HISTORY_AUDIT_RETENTION_DAYS', 'int', 180, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='history audit retention days'),
    _e('ANVIL_HISTORY_LEASE_RETENTION_DAYS', 'ANVIL_HISTORY_LEASE_RETENTION_DAYS', 'HISTORY_LEASE_RETENTION_DAYS', 'int', 30, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='history lease retention days'),
    _e('ANVIL_RUN_CHECKPOINT_RETENTION_DAYS', 'ANVIL_RUN_CHECKPOINT_RETENTION_DAYS', 'RUN_CHECKPOINT_RETENTION_DAYS', 'int', 30, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='终态 run 的 LangGraph checkpoints/writes 保留天数。'),
    _e('ANVIL_ROLE_LOG_RETENTION_DAYS', 'ANVIL_ROLE_LOG_RETENTION_DAYS', 'ROLE_LOG_RETENTION_DAYS', 'int', 30, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='角色日志（run-*.log / role-session.log）保留天数。'),
    _f('ANVIL_HISTORY_RETENTION_VACUUM', 'HISTORY_RETENTION_VACUUM_ENABLED', 'bool', True, FeatureMeta(key='history_retention_vacuum', title='历史清理后空间整理（v1.87.5）', summary='清理后执行 SQLite 增量 VACUUM 回收空闲页；关闭只删除不整理。', description='开启（默认）：历史保留删除数据后执行 incremental_vacuum/VACUUM 回收磁盘空间。关闭（ANVIL_HISTORY_RETENTION_VACUUM=0 等价）：只删除行，不执行 VACUUM，用于排障或规避长写锁。', category='rollback'), owner='runtime', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='清理后执行 SQLite 空间整理（VACUUM / incremental_vacuum）与 PRAGMA optimize。'),
    _f('ANVIL_HISTORY_RETENTION_ANALYZE', 'HISTORY_RETENTION_ANALYZE_ENABLED', 'bool', True, FeatureMeta(key='history_retention_analyze', title='历史清理后统计信息更新（v1.87.5）', summary='清理后执行 ANALYZE/PRAGMA optimize 更新查询计划统计。', description='开启（默认）：历史保留删除数据后对相关表执行 ANALYZE 与 PRAGMA optimize，避免删除后查询计划退化。关闭（ANVIL_HISTORY_RETENTION_ANALYZE=0 等价）：跳过统计更新，仅用于回滚/排障。', category='rollback'), owner='runtime', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='history retention analyze enabled'),
    _e('ANVIL_HISTORY_DELIVERY_RETENTION_DAYS', 'ANVIL_HISTORY_DELIVERY_RETENTION_DAYS', 'HISTORY_DELIVERY_RETENTION_DAYS', 'int', 30, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='Terminal persisted run_deliveries rows and background_jobs rows follow configurable retention too (#457 review fix for #452).'),
    _e('ANVIL_HISTORY_BACKGROUND_JOB_RETENTION_DAYS', 'ANVIL_HISTORY_BACKGROUND_JOB_RETENTION_DAYS', 'HISTORY_BACKGROUND_JOB_RETENTION_DAYS', 'int', 30, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='history background job retention days'),
    _e('ANVIL_DELIVERY_QUEUE_AGING_SECONDS', 'ANVIL_DELIVERY_QUEUE_AGING_SECONDS', 'DELIVERY_QUEUE_AGING_SECONDS', 'float', 120.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='投递队列老化：排队超过 N 秒的消息逐步提升优先级，避免持续到来的 return/delegation 把普通步骤长期压住（0 关闭老化）。'),
    _e('ANVIL_DELIVERY_QUEUE_AGING_STEP', 'ANVIL_DELIVERY_QUEUE_AGING_STEP', 'DELIVERY_QUEUE_AGING_STEP', 'int', 10, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='delivery queue aging step'),
    _e('ANVIL_DELIVERY_QUEUE_MAX_DEPTH', 'ANVIL_DELIVERY_QUEUE_MAX_DEPTH', 'DELIVERY_QUEUE_MAX_DEPTH', 'int', 100, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='每角色内存队列上限（#445 背压）：超出的 run 仍保留在持久化 run_deliveries 排队状态中，只把内存里的轻量引用限制在此深度内，并产生可观测背压信号。'),
    _e('ANVIL_DELIVERY_RETRY_MAX_ATTEMPTS', 'ANVIL_DELIVERY_RETRY_MAX_ATTEMPTS', 'DELIVERY_RETRY_MAX_ATTEMPTS', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#444/#457: persisted delivery failures retry with exponential backoff until the attempt budget is exhausted; queued rows record next_delivery_at/reason.'),
    _e('ANVIL_DELIVERY_RETRY_BACKOFF_SECONDS', 'ANVIL_DELIVERY_RETRY_BACKOFF_SECONDS', 'DELIVERY_RETRY_BACKOFF_SECONDS', 'float', 30.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='delivery retry backoff seconds'),
    _e('ANVIL_DELIVERY_RETRY_MAX_BACKOFF_SECONDS', 'ANVIL_DELIVERY_RETRY_MAX_BACKOFF_SECONDS', 'DELIVERY_RETRY_MAX_BACKOFF_SECONDS', 'float', 600.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='delivery retry max backoff seconds'),
    _e('ANVIL_ROLE_MAX_CONSECUTIVE_TURNS', 'ANVIL_ROLE_MAX_CONSECUTIVE_TURNS', 'ROLE_MAX_CONSECUTIVE_TURNS', 'int', 100, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#454 角色常驻进程内存治理：按最大连续轮次或单角色进程树 RSS 预算计划内回收。 0 关闭对应触发条件；空闲回收沿用 ROLE_IDLE_RELEASE_MINUTES。'),
    _e('ANVIL_ROLE_RSS_BUDGET_MIB', 'ANVIL_ROLE_RSS_BUDGET_MIB', 'ROLE_RSS_BUDGET_MIB', 'int', 1536, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='role rss budget mib'),
    _e('ANVIL_ROLE_RSS_SAMPLE_INTERVAL_SECONDS', 'ANVIL_ROLE_RSS_SAMPLE_INTERVAL_SECONDS', 'ROLE_RSS_SAMPLE_INTERVAL_SECONDS', 'float', 5.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='role rss sample interval seconds'),
    _e('ANVIL_STARVATION_ALERT_SECONDS', 'ANVIL_STARVATION_ALERT_SECONDS', 'STARVATION_ALERT_SECONDS', 'float', 120.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='委派被治理闸门阻塞超过该阈值后，升级为可见 inbox/mention 告警。'),
    _e('ANVIL_RECONCILE_STALE_HOURS', 'ANVIL_RECONCILE_STALE_HOURS', 'RECONCILE_STALE_HOURS', 'float', 24.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='运行态对账：超过该时长的 running/suspended run 或 running workflow 视为陈旧。'),
    _e('ANVIL_SUSPENDED_IDLE_RUN_TTL_SECONDS', 'ANVIL_SUSPENDED_IDLE_RUN_TTL_SECONDS', 'SUSPENDED_IDLE_RUN_TTL_SECONDS', 'float', 86400.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='活跃任务上无步骤的 suspended/idle reply/mention run 的有界 TTL：超时终态化为 abandoned（不物理删除，排除 waiting_human/clarify/step run）。'),
    _e('ANVIL_SUSPENDED_IDLE_MAX_SUSPENDS', 'ANVIL_SUSPENDED_IDLE_MAX_SUSPENDS', 'SUSPENDED_IDLE_MAX_SUSPENDS', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='P6: step-less run repeatedly suspended idle without new messages is abandoned after this many consecutive idle suspensions (0 disables).'),
    _e('ANVIL_SCHEDULER_RECONCILE_AUTO_REPAIR', 'ANVIL_SCHEDULER_RECONCILE_AUTO_REPAIR', 'SCHEDULER_RECONCILE_AUTO_REPAIR', 'bool', False, choices=(), owner='scheduler', scope='process', consumer='anvil.scheduler', test='tests/test_config_registry.py', summary='v1.70 P2-1 / #164：对账 phase 稳态只读，漂移修复只能由 human 显式触发。 置 1 临时恢复旧版 tick 内自动修复（保留一个 release）。'),
    _e('ANVIL_CLEANER', 'ANVIL_CLEANER', 'CLEANER_ENABLED', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='Cleaner：本地检查角色 MEMORY.md 体积（零 token），超限时给该角色排一次自修剪提醒（每天至多一次）。'),
    _e('ANVIL_CLEANER_MAX_BYTES', 'ANVIL_CLEANER_MAX_BYTES', 'CLEANER_MAX_BYTES', 'int', 12000, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='cleaner max bytes'),
    _e('ANVIL_RUN_CAP_ENFORCE', 'ANVIL_RUN_CAP_ENFORCE', 'RUN_CAP_ENFORCE', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='v1.62 #13 运行上限（运行参数，不是预注册阈值）：提交时记录 git numstat； 每片 diff 行数或每任务总时长超限时升级人工，不硬失败。diff 上限初始 400 行 占位，试点阶段一按 P90 重算；0 表示不设上限。时长上限由试点阶段二基线算出， 算出前默认 0（只记录、不升级）。ANVIL_RUN_CAP_ENFORCE=0 时阶段一只记录不执行。'),
    _e('ANVIL_DIFF_CAP_LINES', 'ANVIL_DIFF_CAP_LINES', 'DIFF_CAP_LINES', 'int', 400, choices=(), owner='task', scope='process', consumer='anvil.services.task_workspace', test='tests/test_config_registry.py', summary='diff cap lines'),
    _e('ANVIL_TASK_DURATION_CAP_SECONDS', 'ANVIL_TASK_DURATION_CAP_SECONDS', 'TASK_DURATION_CAP_SECONDS', 'float', 0.0, choices=(), owner='task', scope='process', consumer='anvil.services.task_workspace', test='tests/test_config_registry.py', summary='task duration cap seconds'),
    _e('ANVIL_STEP_NUDGE_SECONDS', 'ANVIL_STEP_NUDGE_SECONDS', 'STEP_NUDGE_SECONDS', 'float', 600.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='工作流步骤停滞看门狗：步骤 run 挂起且无活动超过阈值 → 唤醒角色续跑；超过次数后交给自动恢复。'),
    _e('ANVIL_STEP_IDLE_NUDGE_SECONDS', 'ANVIL_STEP_IDLE_NUDGE_SECONDS', 'STEP_IDLE_NUDGE_SECONDS', 'float', 120.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='空闲挂起的步骤 run（agent 结束 turn 但步骤仍未提交）很快就补一次继续， 不必等满 10 分钟；等待人类/外部工作的挂起不走这条路径。 #370：30 秒会把「仍在正常推进」的步骤也频繁唤醒，放宽到 120 秒。'),
    _e('ANVIL_STEP_MAX_NUDGES', 'ANVIL_STEP_MAX_NUDGES', 'STEP_MAX_NUDGES', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='step max nudges'),
    _e('ANVIL_STEP_WAKE_BUDGET', 'ANVIL_STEP_WAKE_BUDGET', 'STEP_WAKE_BUDGET', 'int', 6, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#370：步骤级总唤醒预算。每次 watchdog nudge 记 1 个唤醒，每次自动恢复记 STEP_MAX_NUDGES 个（恢复会重开一次尝试）。预算 = nudge_count + recovery_count * STEP_MAX_NUDGES；在再 nudge / 再恢复之前检查，超限则用 非可重试的 step_wake_budget_exhausted 失败步骤、升级一次人工，此后不再 nudge 或自动恢复。<=0 关闭预算；ANVIL_STEP_WAKE_BUDGET_ENFORCE=0 回滚整个 新行为（保留旧的 nudge/恢复上限）。'),
    _e('ANVIL_STEP_WAKE_BUDGET_ENFORCE', 'ANVIL_STEP_WAKE_BUDGET_ENFORCE', 'STEP_WAKE_BUDGET_ENFORCE', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='step wake budget enforce'),
    _e('ANVIL_AUTO_RECOVER', 'ANVIL_AUTO_RECOVER', 'AUTO_RECOVER_ENABLED', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='自动可靠性恢复：进程崩溃/超时/上下文溢出/步骤停滞等技术性失败，先按指数退避自动 重排队重试，不 @human（人类可能不在场）；超过预算才判失败并留非阻塞通知。 人工确认点（评审/gate/审批）不受影响，仍走 HITL。'),
    _e('ANVIL_AUTO_RECOVER_MAX_ATTEMPTS', 'ANVIL_AUTO_RECOVER_MAX_ATTEMPTS', 'AUTO_RECOVER_MAX_ATTEMPTS', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#370：10 次自动恢复会在同一 Slice 上反复重读上下文；收紧到 3 次。'),
    _e('ANVIL_EVIDENCE_REMEDIATION_ENABLED', 'ANVIL_EVIDENCE_REMEDIATION_ENABLED', 'EVIDENCE_REMEDIATION_ENABLED', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#505/#507：运行期自动证据与非证据 Context 补齐兜底。running workflow 缺少上游 Agent Evidence / candidate 或 split_plan / working_set / entry_materials / 派生块时，自动幂等重建或重跑对应生产者/前序入口 Slice，复用升级与退避，不创建 HumanTodo；关闭后零自动状态变更。'),
    _e('ANVIL_EVIDENCE_REMEDIATION_MAX_ATTEMPTS', 'ANVIL_EVIDENCE_REMEDIATION_MAX_ATTEMPTS', 'EVIDENCE_REMEDIATION_MAX_ATTEMPTS', 'int', 1, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#505/#507：每条补齐策略（evidence/context/mixed）在每个 Slice 上的最大自动 Attempt 次数；默认 1，耗尽后移交自动升级/退避（#506），不创建 HumanTodo。'),
    _e('ANVIL_EVIDENCE_REMEDIATION_BACKOFF_SECONDS', 'ANVIL_EVIDENCE_REMEDIATION_BACKOFF_SECONDS', 'EVIDENCE_REMEDIATION_BACKOFF_SECONDS', 'float', 30.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#506/#507：自动证据/Context 修复升级后首次自动重试的退避等待秒数（有上限指数退避）。'),
    _e('ANVIL_EVIDENCE_REMEDIATION_BACKOFF_FACTOR', 'ANVIL_EVIDENCE_REMEDIATION_BACKOFF_FACTOR', 'EVIDENCE_REMEDIATION_BACKOFF_FACTOR', 'float', 2.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#506/#507：自动证据/Context 修复连续退避重试的指数倍率（默认 2）。'),
    _e('ANVIL_EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS', 'ANVIL_EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS', 'EVIDENCE_REMEDIATION_MAX_BACKOFF_SECONDS', 'float', 1800.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#506/#507：自动证据/Context 修复退避等待上限秒数（默认 1800）；超过上限按上限持续自动重试，不创建 HumanTodo。'),
    _e('ANVIL_MENTION_DELIVERY_MAX_ATTEMPTS', 'ANVIL_MENTION_DELIVERY_MAX_ATTEMPTS', 'MENTION_DELIVERY_MAX_ATTEMPTS', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='v1.84 mention delivery outbox：调度器按退避唤醒未被请求内消费的投递。 最多尝试次数与每次失败后的等待秒数（逗号分隔，缺省 30s/2m/10m）。'),
    _e('ANVIL_MENTION_DELIVERY_BACKOFF', 'ANVIL_MENTION_DELIVERY_BACKOFF', 'MENTION_DELIVERY_BACKOFF', 'csv_int', (30, 120, 600), choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='mention delivery backoff'),
    _e('ANVIL_MENTION_DELIVERY_BATCH', 'ANVIL_MENTION_DELIVERY_BATCH', 'MENTION_DELIVERY_BATCH', 'int', 50, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='mention delivery batch'),
    _e('ANVIL_MENTION_DELIVERY_DEFER_SECONDS', 'ANVIL_MENTION_DELIVERY_DEFER_SECONDS', 'MENTION_DELIVERY_DEFER_SECONDS', 'int', 300, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='目标 run 处于 submitted/reviewing 等临时不可投递态时的延后重投间隔（秒）； 延后不计入失败重试预算，也不生成 L3 不可达运维卡。'),
    _e('ANVIL_HITL_SELF_HEAL_ENABLED', 'ANVIL_HITL_SELF_HEAL_ENABLED', 'HITL_SELF_HEAL_ENABLED', 'bool', False, choices=(), owner='hitl', scope='process', consumer='anvil.services.hitl_metrics', test='tests/test_config_registry.py', summary='H7: 平台状态自愈。默认关闭；开启后 scheduler tick 自动修复安全类缺陷 （孤儿 run / 非 running 步骤的过期 lease / step-run 脱钩 / 过期 token）， 风险类只生成 l3_ops 运维待办，不自动推进等待人工的状态。'),
    _e('ANVIL_HITL_SELF_HEAL_MAX_PER_TICK', 'ANVIL_HITL_SELF_HEAL_MAX_PER_TICK', 'HITL_SELF_HEAL_MAX_PER_TICK', 'int', 20, choices=(), owner='hitl', scope='process', consumer='anvil.services.hitl_metrics', test='tests/test_config_registry.py', summary='hitl self heal max per tick'),
    _e('ANVIL_HITL_SELF_HEAL_FAILURE_THRESHOLD', 'ANVIL_HITL_SELF_HEAL_FAILURE_THRESHOLD', 'HITL_SELF_HEAL_FAILURE_THRESHOLD', 'int', 2, choices=(), owner='hitl', scope='process', consumer='anvil.services.hitl_metrics', test='tests/test_config_registry.py', summary='hitl self heal failure threshold'),
    _e('ANVIL_HITL_REWORK_ESCALATE_AFTER', 'ANVIL_HITL_REWORK_ESCALATE_AFTER', 'HITL_REWORK_ESCALATE_AFTER', 'int', 3, choices=(), owner='hitl', scope='process', consumer='anvil.services.hitl_metrics', test='tests/test_config_registry.py', summary='H9: consecutive rejects at one decision point before the automatic reject -> rework loop stops and one structured l1_gate escalation todo is raised. 0 disables the threshold (per-step max_rework still applies).'),
    _e('ANVIL_CLARIFY_MAX_ROUNDS', 'ANVIL_CLARIFY_MAX_ROUNDS', 'CLARIFY_MAX_ROUNDS', 'int', 10, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='#371: clarification round budget. The legacy hard-coded value was 10; keep it as the default so existing behaviour is unchanged, while allowing smaller budgets (recommended: 6) to bound automatic clarification loops. The final configured round still forces a complete draft (must_conclude).'),
    _e('ANVIL_MAX_REWORK_CEILING', 'ANVIL_MAX_REWORK_CEILING', 'MAX_REWORK_CEILING', 'int', 0, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='#371: when > 0, clamp unlimited decision rework (-1) to this ceiling at workflow creation/advance so an automatic reject -> rework loop cannot grow without bound. 0 (default) disables clamping and preserves -1 semantics.'),
    _e('ANVIL_HITL_SLA_HOURS', 'ANVIL_HITL_SLA_HOURS', 'HITL_SLA_HOURS', 'json', {}, choices=(), owner='hitl', scope='process', consumer='anvil.services.hitl_metrics', test='tests/test_config_registry.py', summary='hitl sla hours'),
    _e('ANVIL_HITL_SLA_ENABLED', 'ANVIL_HITL_SLA_ENABLED', 'HITL_SLA_ENABLED', 'bool', True, choices=(), owner='hitl', scope='process', consumer='anvil.services.hitl_metrics', test='tests/test_config_registry.py', summary='The SLA phase only computes overdue state and writes at most one reminder audit per todo per day; it never changes todo state or creates decisions.'),
    _e('ANVIL_DISPATCH_MAX_DEPTH', 'ANVIL_DISPATCH_MAX_DEPTH', 'DISPATCH_MAX_DEPTH', 'int', 2, choices=(), owner='dispatch', scope='process', consumer='anvil.services.dispatch_policy', test='tests/test_config_registry.py', summary='派遣子任务：最多沿 source_task_id 链嵌套几层；Agent 之间 mention 自动派遣默认关闭。 人类 @ 与显式 context_mode=dispatch 不受此开关限制。'),
    _f('ANVIL_DISPATCH_AUTO_FROM_MENTION', 'DISPATCH_AUTO_FROM_MENTION', 'bool', False, FeatureMeta(key='dispatch_auto_from_mention', title='Agent 间 @ 自动派遣', summary='Agent 间 @ 判定为独立工作时自动创建派遣子任务；关闭则退回当前 task 回复 run。', description='人类 @ 和显式 context_mode=dispatch 始终可派遣；此开关只控制 Agent 之间的自动升级。开启后：Agent 对无关请求的 @ 会创建不阻塞当前 workflow 的派遣子任务（独立 task 上下文，完成后可自动回切）。关闭后：不创建 child task，也不新建 slice；改为在当前 task 的已有 slice 或任务级上下文创建/复用一个 @ 回复 run。关闭不停止执行，只是不独立建卡；适合先观察 router 判断，再决定是否开启自动派遣。派遣/委派都是子任务：不修改 workflow、不需要 Cindy 介入；派遣提交即完成（无人工评审），委派由派发角色验收并释放父步骤；父 workflow 的最终人工审批不受影响。', category='collaboration'), owner='dispatch', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='dispatch auto from mention'),
    _e('ANVIL_DISPATCH_RETURN_MAX_ATTEMPTS', 'ANVIL_DISPATCH_RETURN_MAX_ATTEMPTS', 'DISPATCH_RETURN_MAX_ATTEMPTS', 'int', 5, choices=(), owner='dispatch', scope='process', consumer='anvil.services.dispatch_policy', test='tests/test_config_registry.py', summary='dispatch return max attempts'),
    _e('ANVIL_DISPATCH_RETURN_WAIT_SECONDS', 'ANVIL_DISPATCH_RETURN_WAIT_SECONDS', 'DISPATCH_RETURN_WAIT_SECONDS', 'float', 900.0, choices=(), owner='dispatch', scope='process', consumer='anvil.services.dispatch_policy', test='tests/test_config_registry.py', summary='dispatch return wait seconds'),
    _e('ANVIL_DISPATCH_TRANSIENT_BACKOFF_SECONDS', 'ANVIL_DISPATCH_TRANSIENT_BACKOFF_SECONDS', 'DISPATCH_TRANSIENT_BACKOFF_SECONDS', 'csv_float', (120.0, 300.0, 600.0, 1800.0), choices=(), owner='dispatch', scope='process', consumer='anvil.services.dispatch_policy', test='tests/test_config_registry.py', summary='连续瞬态失败的退避曲线（秒）：2m / 5m / 10m / 30m；达到阈值后按曲线打开熔断。'),
    _e('ANVIL_DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD', 'ANVIL_DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD', 'DISPATCH_TRANSIENT_CIRCUIT_THRESHOLD', 'int', 3, choices=(), owner='dispatch', scope='process', consumer='anvil.services.dispatch_policy', test='tests/test_config_registry.py', summary='dispatch transient circuit threshold'),
    _e('ANVIL_DISPATCH_QUOTA_COOLDOWN_SECONDS', 'ANVIL_DISPATCH_QUOTA_COOLDOWN_SECONDS', 'DISPATCH_QUOTA_COOLDOWN_SECONDS', 'float', 1800.0, choices=(), owner='dispatch', scope='process', consumer='anvil.services.dispatch_policy', test='tests/test_config_registry.py', summary='配额/限流后的 runtime 冷却窗：窗内同 runtime 的任务都暂停派遣。'),
    _e('ANVIL_PROVIDER_STEP_AUTO_RETRY', 'ANVIL_PROVIDER_STEP_AUTO_RETRY', 'PROVIDER_STEP_AUTO_RETRY_ENABLED', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='A6: provider quota/rate-limit step failures schedule an automatic retry instead of staying failed forever. The delay defaults to the quota cool-down (0 => use DISPATCH_QUOTA_COOLDOWN_SECONDS). Set ANVIL_PROVIDER_STEP_AUTO_RETRY=0 to restore the previous terminal-failure behaviour.'),
    _e('ANVIL_PROVIDER_STEP_AUTO_RETRY_SECONDS', 'ANVIL_PROVIDER_STEP_AUTO_RETRY_SECONDS', 'PROVIDER_STEP_AUTO_RETRY_SECONDS', 'float', 0.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='provider step auto retry seconds'),
    _e('ANVIL_AUTO_HEAL', 'ANVIL_AUTO_HEAL', 'AUTO_HEAL_ENABLED', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='A3/A5 automatic repair pass: stale provider escalation cards and bounded step-less run cleanup. Daily cap covers all auto-heal actions combined.'),
    _e('ANVIL_AUTO_HEAL_DAILY_LIMIT', 'ANVIL_AUTO_HEAL_DAILY_LIMIT', 'AUTO_HEAL_DAILY_LIMIT', 'int', 200, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='auto heal daily limit'),
    _e('ANVIL_STEP_LESS_RESERVE_RUNTIME', 'ANVIL_STEP_LESS_RESERVE_RUNTIME', 'STEP_LESS_RESERVE_RUNTIME', 'int', 1, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='A5/A8: reserve execution slots for workflow step runs so background step-less runs (mentions, reminders, planning) cannot fill the runtime/system pools and starve pending steps. Applied only to step-less admission; caps <= 1 are never reduced to zero.'),
    _e('ANVIL_STEP_LESS_RESERVE_SYSTEM', 'ANVIL_STEP_LESS_RESERVE_SYSTEM', 'STEP_LESS_RESERVE_SYSTEM', 'int', 1, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='step less reserve system'),
    _e('ANVIL_DELEGATION_WAIT_SECONDS', 'ANVIL_DELEGATION_WAIT_SECONDS', 'DELEGATION_WAIT_SECONDS', 'float', 21600.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='父 step 等待委派负责人干活时，看门狗最多静默多久（秒）；超时后恢复 nudge， 由父 step 明确上报/等待人工处理，避免无限期静默。'),
    _e('ANVIL_WAKE_REQUEST_LEASE_SECONDS', 'ANVIL_WAKE_REQUEST_LEASE_SECONDS', 'WAKE_REQUEST_LEASE_SECONDS', 'float', 120.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='唤醒队列在 processing 状态的租约：调度器崩溃后超过该时长重新排队。'),
    _e('ANVIL_WAKE_REQUEST_MAX_ATTEMPTS', 'ANVIL_WAKE_REQUEST_MAX_ATTEMPTS', 'WAKE_REQUEST_MAX_ATTEMPTS', 'int', 24, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='目标仍 running/pump 失败时的最大重试次数；超过后保留 wake_note 并放弃本次请求。'),
    _e('ANVIL_CONTEXT_RETURN_MAX_ATTEMPTS', 'ANVIL_CONTEXT_RETURN_MAX_ATTEMPTS', 'CONTEXT_RETURN_MAX_ATTEMPTS', 'int', 5, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='context return max attempts'),
    _e('ANVIL_CONTEXT_RETURN_BACKOFF_SECONDS', 'ANVIL_CONTEXT_RETURN_BACKOFF_SECONDS', 'CONTEXT_RETURN_BACKOFF_SECONDS', 'float', 30.0, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='context return backoff seconds'),
    _e('ANVIL_CONTEXT_RETURN_MAX_WAIT_SECONDS', 'ANVIL_CONTEXT_RETURN_MAX_WAIT_SECONDS', 'CONTEXT_RETURN_MAX_WAIT_SECONDS', 'float', 900.0, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='回切标记最多阻塞多久（秒）；超过后 resolver/看门狗都不再等待。'),
    _e('ANVIL_AUTO_RECOVER_BACKOFF_SECONDS', 'ANVIL_AUTO_RECOVER_BACKOFF_SECONDS', 'AUTO_RECOVER_BACKOFF_SECONDS', 'float', 120.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='auto recover backoff seconds'),
    _e('ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS', 'ANVIL_AUTO_RECOVER_MAX_BACKOFF_SECONDS', 'AUTO_RECOVER_MAX_BACKOFF_SECONDS', 'float', 1800.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='auto recover max backoff seconds'),
    _e('ANVIL_RUN_AUTO_RECOVER', 'ANVIL_RUN_AUTO_RECOVER', 'RUN_AUTO_RECOVER_ENABLED', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='非 workflow 的普通任务/回复/派遣 run 失败后的自动恢复。'),
    _e('ANVIL_RUN_AUTO_RECOVER_MAX_ATTEMPTS', 'ANVIL_RUN_AUTO_RECOVER_MAX_ATTEMPTS', 'RUN_AUTO_RECOVER_MAX_ATTEMPTS', 'int', 3, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='run auto recover max attempts'),
    _e('ANVIL_RUN_AUTO_RECOVER_MAX_AGE_SECONDS', 'ANVIL_RUN_AUTO_RECOVER_MAX_AGE_SECONDS', 'RUN_AUTO_RECOVER_MAX_AGE_SECONDS', 'float', 86400.0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='run auto recover max age seconds'),
    _e('ANVIL_TECHNICAL_FAILURE_FRESH_CONTEXT', 'ANVIL_TECHNICAL_FAILURE_FRESH_CONTEXT', 'TECHNICAL_FAILURE_FRESH_CONTEXT', 'bool', True, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='v1.87 #368：技术失败（超时/进程丢失/环境错误/崩溃/供应商错误）在重试前清空该 Slice 的 Native Session，并注入 ≤500 token 的结构化失败注记；人工驳回/返工/澄清 保留原会话，后端重启（system_restart）不算 agent 失败。默认开启，设 0 可回滚到 旧行为（沿用原会话重试，不注入技术失败注记）。'),
    _e('ANVIL_RUN_TOKEN_BUDGET', 'ANVIL_RUN_TOKEN_BUDGET', 'RUN_TOKEN_BUDGET', 'int', 0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#369: 单 Run token 预算。0 = 关闭。试点上限按已完成 Run 的 P95 推导： 参考 workload 的 P95 ≈ 17.5M，取约 1.7 倍即 30M 作为首批试点上限。'),
    _e('ANVIL_RUN_TOKEN_BUDGET_MODE', 'ANVIL_RUN_TOKEN_BUDGET_MODE', 'RUN_TOKEN_BUDGET_MODE', 'choice', 'shadow', choices=('shadow', 'enforce'), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='shadow（默认）：只写 warning/exceeded 审计；enforce：失败 Run、跳过自动恢复并 创建 l3_ops HumanTodo，由人决定提高预算或拆分 Slice。'),
    _e('ANVIL_RUN_TOKEN_BUDGET_WARN_RATIO', 'ANVIL_RUN_TOKEN_BUDGET_WARN_RATIO', 'RUN_TOKEN_BUDGET_WARN_RATIO', 'float', 0.8, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='run token budget warn ratio'),
    _e('ANVIL_STEP_TOKEN_BUDGET', 'ANVIL_STEP_TOKEN_BUDGET', 'STEP_TOKEN_BUDGET', 'int', 0, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#376: 聚合预算。0 = 关闭。SLICE 级按 (task_id, step_id) 汇总所有 Run； LOGICAL_STEP 级按 (task_id, loop_id, body_step_id) 汇总所有 Cycle。 模式可独立于单 Run：默认沿用 RUN_TOKEN_BUDGET_MODE（shadow → enforce）。'),
    _e('ANVIL_LOGICAL_STEP_TOKEN_BUDGET', 'ANVIL_LOGICAL_STEP_TOKEN_BUDGET', 'LOGICAL_STEP_TOKEN_BUDGET', 'int', 0, choices=(), owner='platform', scope='process', consumer='anvil.db.connection', test='tests/test_config_registry.py', summary='logical step token budget'),
    _e('ANVIL_STEP_TOKEN_BUDGET_MODE', 'ANVIL_STEP_TOKEN_BUDGET_MODE', 'STEP_TOKEN_BUDGET_MODE', 'choice', 'shadow', choices=('shadow', 'enforce'), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='step token budget mode'),
    _e('ANVIL_STEP_TOKEN_BUDGET_WARN_RATIO', 'ANVIL_STEP_TOKEN_BUDGET_WARN_RATIO', 'STEP_TOKEN_BUDGET_WARN_RATIO', 'float', 0.8, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='step token budget warn ratio'),
    _f('ANVIL_RESTART_RECOVERY_RECURRING', 'RESTART_RECOVERY_RECURRING', 'bool', True, FeatureMeta(key='restart_recovery_recurring', title='重启恢复每 tick 重试（v1.70）', summary='后端重启后被跳过的 run 在后续 tick 继续恢复；关闭回到一次性启动恢复。', description='开启（默认）：重启恢复是每 tick 的常规阶段，角色忙/退避未到/pump 瞬态失败而跳过的 run 会在后续 tick 继续尝试，并保留每角色串行、3 次上限与指数退避。关闭：回到 v1.69 的一次性启动恢复（成功恢复一个 run 后本进程不再重试），仅用于回滚排障；被跳过的 run 可能永久停在 suspended。', category='rollback'), owner='platform', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='---- v1.70 rollback flags (new path default, old path kept for one release) ---- 1) 重启恢复：默认每 tick 常规阶段；关闭后回到 v1.69 的「启动后成功一次即停止」 一次性恢复（被角色忙/退避跳过的 run 不再在后续 tick 重试）。'),
    _f('ANVIL_STRICT_STATE_CAS', 'STRICT_STATE_CAS', 'bool', True, FeatureMeta(key='strict_state_cas', title='严格状态 CAS（v1.70）', summary='run/task 状态迁移必须命中允许的来源状态；关闭回到旧的无守卫写入。', description='开启（默认）：所有带 from_statuses 的状态迁移做 compare-and-set，终态不可被并发覆盖/复活。关闭：忽略 from_statuses 直接写目标状态，回到 v1.69 行为，仅用于回滚排障，会重新引入取消/完成被覆盖的风险。', category='rollback'), owner='platform', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='2) 状态 CAS：默认所有带 from_statuses 的迁移严格 CAS；关闭后忽略 from_statuses，回到 v1.69 的无守卫写入（仅用于回滚排障）。'),
    _f('ANVIL_SSE_EVENT_DRIVEN', 'SSE_EVENT_DRIVEN', 'bool', True, FeatureMeta(key='sse_event_driven', title='SSE 事件驱动（v1.70）', summary='有界队列、按状态变化发布；关闭回到每 5 秒无条件广播。', description='开启（默认）：每个订阅有界队列，tick 合并、仅状态变化时发布，空闲只发keep-alive；慢客户端不会导致内存增长。关闭：回到 v1.69 的无界队列与每 5 秒无条件 tick 广播，仅用于回滚排障。', category='rollback'), owner='scheduler', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='3) SSE：默认事件驱动（有界队列、按变化发布）；关闭后回到旧的每 5 秒无条件 广播 + 无界队列。'),
    _e('ANVIL_AGENT_ROLE_EXPAND_DAILY', 'ANVIL_AGENT_ROLE_EXPAND_DAILY', 'AGENT_ROLE_EXPAND_DAILY', 'int', 3, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='Agent 自行扩展团队（Raft 风格）：继承创建者 runtime；受每日配额与总角色数限制。'),
    _e('ANVIL_MAX_ROLES', 'ANVIL_MAX_ROLES', 'MAX_ROLES', 'int', 20, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='max roles'),
    _e('ANVIL_AUTO_DISPATCH', 'ANVIL_AUTO_DISPATCH', 'AUTO_DISPATCH', 'bool', False, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='自动派发（默认关）：todo 任务是否由调度器自动 wake 第一个角色。关闭时派发完全由「指派并执行」手动决定。'),
    _f('ANVIL_KNOWLEDGE_REPOS', 'KNOWLEDGE_REPOS_ENABLED', 'bool', True, FeatureMeta(key='knowledge_repos', title='主题知识库自动绑定', summary='建任务时自动识别并绑定主题知识库；低相关时创建任务级知识库。', description='开启后：创建任务时按标题、描述和标签自动识别并绑定最多 3 个主题知识库；相关性低于阈值且有主题信号时，在任务工作空间内创建任务级知识库。关闭后：不自动绑定或创建，已有绑定保留，新任务回退到 shared/legacy 检索范围。', category='knowledge'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='任务 → 知识 repo 自动绑定（2026-10-24）。 执行仓库仍是单值 tasks.repo；这里是多值 knowledge repos，仅影响 lessons/notes 检索。'),
    _e('ANVIL_KNOWLEDGE_BINDING_MODE', 'ANVIL_KNOWLEDGE_BINDING_MODE', 'KNOWLEDGE_BINDING_MODE', 'choice', 'auto', choices=('off', 'suggest', 'auto'), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='knowledge binding mode'),
    _e('ANVIL_KNOWLEDGE_BINDING_HIGH', 'ANVIL_KNOWLEDGE_BINDING_HIGH', 'KNOWLEDGE_BINDING_HIGH', 'float', 0.62, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='knowledge binding high'),
    _e('ANVIL_KNOWLEDGE_BINDING_SUGGEST', 'ANVIL_KNOWLEDGE_BINDING_SUGGEST', 'KNOWLEDGE_BINDING_SUGGEST', 'float', 0.38, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='knowledge binding suggest'),
    _e('ANVIL_KNOWLEDGE_BINDING_MAX_REPOS', 'ANVIL_KNOWLEDGE_BINDING_MAX_REPOS', 'KNOWLEDGE_BINDING_MAX_REPOS', 'int', 3, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='knowledge binding max repos'),
    _e('ANVIL_KNOWLEDGE_BINDING_GAP', 'ANVIL_KNOWLEDGE_BINDING_GAP', 'KNOWLEDGE_BINDING_GAP', 'float', 0.15, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='knowledge binding gap'),
    _e('ANVIL_SHARED_LESSON_SOFT_CAP', 'ANVIL_SHARED_LESSON_SOFT_CAP', 'SHARED_LESSON_SOFT_CAP', 'int', 80, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='共享经验软阈值：只统计 approved + active + ready；达到后仅提示复审，不阻断批准。'),
    _e('ANVIL_LESSON_RETRIEVAL_MODE', 'ANVIL_LESSON_RETRIEVAL_MODE', 'LESSON_RETRIEVAL_MODE', 'choice', 'relevance', choices=('legacy', 'shadow', 'relevance'), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='共享经验检索模式：legacy（旧选法）| shadow（注入旧结果、记录新候选）| relevance（注入新结果）。 v1.88.0 起默认 relevance（作用域与质量门修复后默认开启）；设为 shadow/legacy 可回滚。'),
    _e('ANVIL_LESSON_RETRIEVAL_LIMIT', 'ANVIL_LESSON_RETRIEVAL_LIMIT', 'LESSON_RETRIEVAL_LIMIT', 'int', 4, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='lesson retrieval limit'),
    _e('ANVIL_LESSON_RETRIEVAL_BUDGET_CHARS', 'ANVIL_LESSON_RETRIEVAL_BUDGET_CHARS', 'LESSON_RETRIEVAL_BUDGET_CHARS', 'int', 1500, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='lesson retrieval budget chars'),
    _e('ANVIL_LESSON_RETRIEVAL_MIN_SCORE', 'ANVIL_LESSON_RETRIEVAL_MIN_SCORE', 'LESSON_RETRIEVAL_MIN_SCORE', 'float', 0.5, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='确定性打分的最低相关度；低于它视为“任务不需要这条经验”，返回零条。'),
    _e('ANVIL_LESSON_RETRIEVAL_EVENT_RETENTION_DAYS', 'ANVIL_LESSON_RETRIEVAL_EVENT_RETENTION_DAYS', 'LESSON_RETRIEVAL_EVENT_RETENTION_DAYS', 'int', 30, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='召回事件保留天数；写入时顺带清理更早事件，避免表无限增长。'),
    _e('ANVIL_LESSON_CONSOLIDATION_MODE', 'ANVIL_LESSON_CONSOLIDATION_MODE', 'LESSON_CONSOLIDATION_MODE', 'choice', 'enforce', choices=('shadow', 'enforce'), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='共享经验整合（#322 L2）：shadow 只做决策与审计，enforce 才会由薄 apply 写库。 v1.88.0 起默认 enforce（作用域与质量门修复后默认开启）；回滚方式：环境变量 ANVIL_LESSON_CONSOLIDATION_MODE=shadow + 重启。 不登记到 services.features.FLAGS：该表只接受布尔开关，而这里是 shadow|enforce 字符串模式，布尔转换会把模式误写成 True/False。'),
    _f('ANVIL_LESSON_CONSOLIDATION_ENFORCE', 'LESSON_CONSOLIDATION_ENFORCE', 'bool', True, FeatureMeta(key='lesson_consolidation_enforce', title='共享经验整合 enforce', summary='自动合并/替换相似经验并自动批准无歧义新卡；关闭则只审计（shadow）。', description='开启后：写入与每小时池任务会把相似经验自动合并/替换，质量门通过的无歧义新卡自动批准；0.60–0.85 的歧义卡进入 lesson_consolidation 例外队列，由 human 在收件箱选择「确认合并」或「保留分开」。关闭后：只写 lesson.consolidation 审计，不修改 lessons 表；新卡仍走普通审批。开关右侧显示累计自动批准数与当前待处理例外数；切换立即生效，无需重启。', category='knowledge'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/test_lesson_consolidation_flag.py', summary='工具页「功能开关」的动态布尔镜像：默认跟随上面的环境变量模式（v1.88.0 默认 enforce）；开关切换时 features 会同步回 LESSON_CONSOLIDATION_MODE，避免两个来源分叉。'),
    _e('ANVIL_LESSON_CONSOLIDATION_AUTO_MERGE_SCORE', 'ANVIL_LESSON_CONSOLIDATION_AUTO_MERGE_SCORE', 'LESSON_CONSOLIDATION_AUTO_MERGE_SCORE', 'float', 0.85, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='相似度 >= auto_merge 才能自动合并/替换；[ambiguous, auto_merge) 进人工例外队列。'),
    _e('ANVIL_LESSON_CONSOLIDATION_AMBIGUOUS_SCORE', 'ANVIL_LESSON_CONSOLIDATION_AMBIGUOUS_SCORE', 'LESSON_CONSOLIDATION_AMBIGUOUS_SCORE', 'float', 0.6, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='lesson consolidation ambiguous score'),
    _e('ANVIL_LESSON_CONSOLIDATION_POOL_LIMIT', 'ANVIL_LESSON_CONSOLIDATION_POOL_LIMIT', 'LESSON_CONSOLIDATION_POOL_LIMIT', 'int', 200, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='每次池扫描的有界上限；留作按 repo 轮转的预算（这是“处理哪些卡”的切片， 不再是“拿来比较的候选上限”）。'),
    _e('ANVIL_LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS', 'ANVIL_LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS', 'LESSON_CONSOLIDATION_POOL_INTERVAL_SECONDS', 'int', 3600, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='lesson consolidation pool interval seconds'),
    _e('ANVIL_LESSON_CONSOLIDATION_CANDIDATE_LIMIT', 'ANVIL_LESSON_CONSOLIDATION_CANDIDATE_LIMIT', 'LESSON_CONSOLIDATION_CANDIDATE_LIMIT', 'int', 100, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='候选生成上限：同 repo 取 token 重叠 top-K，其他 repo 取 top-M 用于 link suggestion；精确指纹命中永远包含。两者只约束比较集，不影响相似度算法。'),
    _e('ANVIL_LESSON_CONSOLIDATION_CROSS_REPO_LIMIT', 'ANVIL_LESSON_CONSOLIDATION_CROSS_REPO_LIMIT', 'LESSON_CONSOLIDATION_CROSS_REPO_LIMIT', 'int', 20, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='lesson consolidation cross repo limit'),
    _e('ANVIL_LESSON_CONSOLIDATION_AUTO_APPROVE', 'ANVIL_LESSON_CONSOLIDATION_AUTO_APPROVE', 'LESSON_CONSOLIDATION_AUTO_APPROVE', 'bool', True, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='#323 L3: enforce 模式下，质量门通过且判定为 new 的卡自动批准；默认开启。'),
    _e('ANVIL_LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS', 'ANVIL_LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS', 'LESSON_CONSOLIDATION_REVERT_WINDOW_SECONDS', 'int', 604800, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='#325: supersede 只能在可撤销窗口内回滚（默认 7 天）；超窗的历史替换拒绝撤销。'),
    _e('ANVIL_KNOWLEDGE_REPO_CREATE_MODE', 'ANVIL_KNOWLEDGE_REPO_CREATE_MODE', 'KNOWLEDGE_REPO_CREATE_MODE', 'choice', 'auto', choices=('auto', 'suggest', 'off'), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='Phase 1：主题知识库自动识别/创建；<50% 时在 task workspace 内建任务级知识库。'),
    _e('ANVIL_KNOWLEDGE_REPO_CREATE_THRESHOLD', 'ANVIL_KNOWLEDGE_REPO_CREATE_THRESHOLD', 'KNOWLEDGE_REPO_CREATE_THRESHOLD', 'float', 0.5, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='knowledge repo create threshold'),
    _f('ANVIL_EXPERIENCE_CAPTURE', 'EXPERIENCE_CAPTURE_ENABLED', 'bool', True, FeatureMeta(key='experience_capture', title='自动经验捕获', summary='任务完成、失败、返工或评审驳回时，自动生成待审批知识草稿。', description='开启后：任务完成、步骤实质失败、返工或评审驳回时，自动生成 proposed 知识草稿。任务已绑定主题知识库时写入该主题库，否则写入任务级知识库的 drafts/。捕获不调用 LLM、不读取角色私有 notes，也不会自动批准。关闭后：不会自动生成草稿，只能由角色/人类显式写入或手动晋升。', category='knowledge'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='Phase 2：任务执行经验自动草稿（proposed，人工批准）；默认开启，可在「工具」页关闭。'),
    _f('ANVIL_KNOWLEDGE_HARVEST_REMINDER', 'KNOWLEDGE_HARVEST_REMINDER_ENABLED', 'bool', True, FeatureMeta(key='knowledge_harvest_reminder', title='任务完成知识收割提醒', summary='任务 done 后自动提醒 Cindy 收割任务/主题/频道知识。', description='开启后：Cindy 规划完成且 human 落板 workflow 时自动生成一条 when(task done) 提醒，任务完成时触发 Cindy 用任务上下文整理任务知识、主题知识与频道知识；Cindy 只写 proposed/待审草稿，不自动批准，人工/任务参与者批准后生效。取消/删除任务会移除未触发提醒，重新打开已落板任务会补回。关闭后：不再自动生成提醒，已有提醒保留；仍可手工创建 when 提醒。', category='knowledge'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='任务完成后的知识收割：自动生成 when(task done) 提醒，触发 Cindy 收割任务/主题/频道知识。'),
    _f('ANVIL_KNOWLEDGE_LLM_CLEANING', 'KNOWLEDGE_LLM_CLEANING_ENABLED', 'bool', False, FeatureMeta(key='knowledge_llm_cleaning', title='LLM 知识清洗', summary='人工按需把 proposed 知识卡整理成“场景/效果/证据”结构。', description='开启后：可在主题知识库审批页对单张 proposed 卡执行“LLM 清洗预览”，查看字段/正文 diff 和引用后再决定是否应用；也可用 CLI 小批量 dry-run。清洗只写回 proposed，不自动批准，不编造证据，失败时保留原卡。关闭后：隐藏清洗入口，API 返回 409；质量门仍生效。', category='knowledge'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='知识质量：人工按需 LLM 清洗（默认关闭；不自动批准）。'),
    _f('ANVIL_CINDY_CLARIFICATION', 'CINDY_CLARIFICATION_ENABLED', 'bool', True, FeatureMeta(key='cindy_clarification', title='Cindy 规划前澄清', summary='Cindy 首次规划任务前先澄清意图、确认任务简报与流程强度。', description='开启后：Cindy 在首次规划阶段先进入澄清对话（每轮 1-3 个带推荐答案的问题），产出结构化任务简报；human 在任务会话的简报卡确认或跳过后，才允许创建 workflow 草案并启动 planner。流程强度在澄清阶段选择，未确认简报时服务端拒绝 workflow 草案。只影响 Cindy 的首次规划阶段；已有 workflow、已执行、非 todo 任务完全不受影响。关闭后：Cindy 回到直接规划，已有澄清状态不影响已启动的 run。', category='workflow'), owner='workflow', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.51 Cindy 规划前澄清：首次规划阶段先澄清再规划；默认开启。'),
    _f('ANVIL_PLANNING_V2', 'PLANNING_V2', 'bool', True, FeatureMeta(key='planning_v2', title='规划链路 v2', summary='Cindy 使用模板化协议、单次上下文包、loop v2 与运行时切片。', description='开启后：Cindy 使用外置 Markdown 模板、冷/热唤醒上下文包、loop kind/硬上限、plan_shape flat/loop/auto 与 plan_slices 运行时 cycles。关闭后：上下文装配与澄清轮次回退到旧路径；提示词已外置为模板，完整回退到 v1.65 仍需版本回滚。', category='context'), owner='workflow', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.66 规划链路总开关：关闭后子开关一并回退。注意提示词已外置为模板， 完整回退到 v1.65 的 Python 字符串提示词仍需版本回滚。'),
    _e('ANVIL_CLARIFY_ROUNDS_ANY_MENTION', 'ANVIL_CLARIFY_ROUNDS_ANY_MENTION', 'CLARIFY_ROUNDS_ANY_MENTION', 'bool', False, choices=(), owner='workflow', scope='process', consumer='anvil.services.workflow', test='tests/test_config_registry.py', summary='澄清轮次统计：默认只统计带合法 anvil-questions 块的问题批次（同一回合 按 run_id 去重）；打开回滚开关 ANVIL_CLARIFY_ROUNDS_ANY_MENTION=1 后 回退旧规则——任意 planner→human mention 都计一轮。'),
    _f('ANVIL_ROLE_RSI', 'ROLE_RSI_ENABLED', 'bool', True, FeatureMeta(key='role_rsi', title='角色 RSI（总开关）', summary='角色 RSI 总开关：从任务中复盘、积累经验并产生演进候选。', description='开启后：任务完成写回执；满足条件时在角色空闲窗口反思，产出经验卡、候选和运行时提案；所有晋级仍需人工。关闭后：不产生观测/候选，现有行为不变。仍需角色 definition.rsi.enabled=true 才参与闭环。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.50 角色 RSI：v1.88.0 起默认开启（仍受角色 definition.rsi.enabled 门控）；设为 0 可整体回滚。'),
    _e('ANVIL_ROLE_EVALUATION', 'ANVIL_ROLE_EVALUATION', 'ROLE_EVALUATION_ENABLED', 'bool', False, choices=(), owner='rsi', scope='process', consumer='anvil.services.rsi', test='tests/test_config_registry.py', summary='v1.85 ticket 03: shadow role execution evaluation (compute + persist). Default off; opening it never changes task status or review behavior.'),
    _f('ANVIL_ROLE_EVALUATION_UI', 'ROLE_EVALUATION_UI', 'bool', False, FeatureMeta(key='role_evaluation_ui', title='角色执行评分（只读 UI）', summary='任务详情展示各角色系统执行评分，角色页展示聚合与趋势；不做排行榜。', description='开启后：done/closed 任务详情页显示只读的「执行评分」卡片，按角色展示系统分、置信度、policy kind、可展开的 breakdown 与证据链接；证据不足的角色显示 insufficient_evidence，不显示 0 分。角色页展示该角色的聚合（n、均值、中位数、分布、样本不足/低置信数量、按 policy_kind 分组、人工校准汇总），样本少于 5 时标注“样本不足”且不展示趋势，不做跨角色排名或对比。只读，不提供人工校准入口，也不改变评审/任务状态。关闭后：卡片、评分面板和评分请求都不出现，页面行为不变；已有评分记录仍可通过只读 API 读取。与 ANVIL_ROLE_EVALUATION（计算开关）相互独立：关闭计算不会删除历史评分。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.85 ticket 06/07: read-only role execution evaluation UI (task-detail card and role-page aggregate). Independent of ROLE_EVALUATION_ENABLED so historical rows stay readable after the compute flag is rolled back. Default off; the read APIs are always served.'),
    _f('ANVIL_ROLE_EVALUATION_HUMAN', 'ROLE_EVALUATION_HUMAN', 'bool', False, FeatureMeta(key='role_evaluation_human', title='角色执行评分（人工校准）', summary='done 任务详情提供可选的人工采纳/调整/跳过，不覆盖系统分与任务状态。', description='开启且「角色执行评分（只读 UI）」同时开启时：done 任务详情的执行评分卡片提供一次可选人工校准——采纳系统分、调整为 1–5 分（可附 2000 字内评论）或跳过。人工结果写入独立 annotation，不覆盖系统分、不创建收件箱待办、不进入评审、不改变任务状态；跳过后不再提示；closed 任务不展示校准入口。关闭后：只读评分卡片不受影响，annotation 端点返回 404。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.85 ticket 08: optional human calibration endpoint. Default off; the read-only system evaluations remain available regardless.'),
    _f('ANVIL_ROLE_EVALUATION_RSI_EVIDENCE', 'ROLE_EVALUATION_RSI_EVIDENCE', 'bool', False, FeatureMeta(key='role_evaluation_rsi_evidence', title='角色执行评分（RSI 证据）', summary='把脱敏的执行评价聚合接入 RSI evidence 与 rsi show；默认关闭。', description='开启且 RSI 总开关开启时：rsi_episodes.build_evidence 与 rsi show / status 增加只读 evaluations 块，包含系统分聚合（n、均值、中位数、分布、证据不足数、按 policy_kind 分组）、人工校准汇总（采纳率、平均偏差）以及最近任务的 policy_kind / 分数 / 置信度。逐任务人工评论、评分人身份与原始 annotation 文本永不进入证据。评分不进入 soak_check、promote/reject、自动回滚或任务 readiness；关闭后不再输出该块，历史评分仍可只读读取。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.85 ticket 11 (Phase 4): expose a redacted evaluation aggregate to RSI evidence and ``rsi show``. Default off; never enters soak / promotion / rollback / readiness.'),
    _f('ANVIL_ROLE_RSI_AUTONOMOUS_KNOWLEDGE', 'ROLE_RSI_AUTONOMOUS_KNOWLEDGE', 'bool', False, FeatureMeta(key='role_rsi_autonomous_knowledge', title='RSI 自主知识卡', summary='允许 RSI 把成功任务的经验直接写成角色私有经验卡。', description='开启后：成功任务提炼的经验卡可自主写入，仍受质量、去重和实践门控制；失败/返工只写 draft。关闭后：所有知识卡都要人工批准。不改系统提示、工具或权限。v1.85.1 起默认关闭：检索知识必须通过不可信数据边界（作用域过滤、不覆盖 Charter、不授予工具权限、提示注入拒绝）后才允许开启。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='#334 release gate: autonomous knowledge generation stays off until the untrusted-data boundary (scope filtering, no Charter override, no tool grant, prompt-injection rejection) is verified. Flip to "1" only after that suite is green.'),
    _f('ANVIL_ROLE_RSI_REFLECTION', 'ROLE_RSI_REFLECTION', 'bool', True, FeatureMeta(key='role_rsi_reflection', title='RSI 反思 run', summary='让角色在空闲窗口复盘近期任务，生成候选与经验。', description='开启后：满足触发条件时创建一次性反思 run，消耗角色 runtime token；任务唤醒会抢占。关闭后：只积累 observation，不调用模型。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='role rsi reflection'),
    _e('ANVIL_ROLE_RSI_EVAL_AUTO', 'ANVIL_ROLE_RSI_EVAL_AUTO', 'ROLE_RSI_EVAL_AUTO', 'bool', True, choices=(), owner='rsi', scope='process', consumer='anvil.services.rsi', test='tests/test_config_registry.py', summary='v1.85: every human-approval RSI candidate must carry a promote verdict from the automatic evaluator. Auto-enqueue is on by default; the suite is the hidden replay set used for the comparison.'),
    _e('ANVIL_ROLE_RSI_EVAL_SUITE', 'ANVIL_ROLE_RSI_EVAL_SUITE', 'ROLE_RSI_EVAL_SUITE', 'str', 'default', choices=(), owner='rsi', scope='process', consumer='anvil.services.rsi', test='tests/test_config_registry.py', summary='role rsi eval suite'),
    _f('ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE', 'ROLE_RSI_EVAL_BASELINE_CACHE', 'bool', True, FeatureMeta(key='role_rsi_eval_baseline_cache', title='RSI 评估 baseline 重放缓存', summary='同一 baseline 套件在多个候选间只重放一次；候选重放永不缓存。', description='开启（默认）：评估器按 suite digest、baseline version、item digest、eval config digest 与 baseline working set hash 缓存 baseline 重放结果。相同 key 的后续候选直接复用，任一 digest 变化即失效；候选回放始终重新执行，不会写入缓存。缓存只复用 baseline 评分/费用数据，不改变评估结论；eval 用量仍只记在 eval_runs.cost_json，不写入 token_usage。关闭：每次候选评估都重新重放 baseline，回到 v1.86 行为，仅用于回滚排障。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='#367: reuse a baseline replay across candidates when the suite, baseline version, item, eval config and baseline working set are all unchanged. Candidate replays are never cached. Default on; roll back via ANVIL_ROLE_RSI_EVAL_BASELINE_CACHE=0 or the matching feature flag.'),
    _f('ANVIL_ROLE_RSI_AUTO_ROLLBACK', 'ROLE_RSI_AUTO_ROLLBACK', 'bool', True, FeatureMeta(key='role_rsi_auto_rollback', title='RSI SOAKING 自动回滚', summary='晋级后观察窗内表现变差时，自动回到上一批准版本。', description='开启后：新版本晋级后持续看实际成功率和返工，连续退化超过噪声阈值就切回上一个曾人工批准的版本，并写审计。只回到人工批准过的状态，不会自动晋级；关闭后只告警，由人工回滚。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='role rsi auto rollback'),
    _f('ANVIL_ROLE_RSI_RUBRIC_JUDGE', 'ROLE_RSI_RUBRIC_JUDGE', 'bool', False, FeatureMeta(key='role_rsi_rubric_judge', title='RSI rubric judge', summary='没有确定性验收时，用固定评分器给出诊断。', description='开启后：可用冻结 rubric judge 产出诊断，但需要人工校准（κ≥0.6）和抽检；结论仍封顶 inconclusive，不能单独作为晋级依据。默认关闭；优先使用确定性 verifier。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='role rsi rubric judge'),
    _f('ANVIL_ROLE_RSI_LOCK_STRATEGY', 'ROLE_RSI_LOCK_STRATEGY', 'bool', False, FeatureMeta(key='role_rsi_lock_strategy', title='锁定 Strategy 直写', summary='agent 不能直接改 instruction/principles，只能提候选。', description='开启后：agent 直写 instruction 会被拒绝；追加准则会转成待审批候选；human 直写仍可用。正式启用 RSI 的角色建议开启，避免绕过反思与评估。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='role rsi lock strategy'),
    _f('ANVIL_ROLE_RSI_STRATEGY_PUBLISHING', 'ROLE_RSI_STRATEGY_PUBLISHING', 'bool', False, FeatureMeta(key='role_rsi_strategy_publishing', title='Strategy 发布', summary='允许把 Strategy 候选/直写发布到生产；默认关闭。', description='关闭（默认）：Strategy 候选（principles、instruction.strategy、playbook 编辑）与直接写 instruction/principles 在应用或发布入口被拒绝，并写审计，角色内容不变；知识卡演进仍照常可用。开启后：通过评估的 Strategy 候选与人工直写可以发布到角色内容。该开关只控制 Strategy，不影响知识卡。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='Strategy publishing ships off: candidate code stays, but apply/publish entries refuse Strategy edits until a human explicitly enables it (#333).'),
    _e('ANVIL_ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS', 'ANVIL_ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS', 'ROLE_RSI_MAX_GLOBAL_ACTIVE_RUNS', 'int', 2, choices=(), owner='rsi', scope='process', consumer='anvil.services.rsi', test='tests/test_config_registry.py', summary='role rsi max global active runs'),
    _e('ANVIL_ROLE_RSI_COMPLETION_P95_TARGET_MS', 'ANVIL_ROLE_RSI_COMPLETION_P95_TARGET_MS', 'ROLE_RSI_COMPLETION_P95_TARGET_MS', 'float', 50.0, choices=(), owner='rsi', scope='process', consumer='anvil.services.rsi', test='tests/test_config_registry.py', summary='v1.85.1 #336: completion-path RSI overhead budget (p95, milliseconds).'),
    _f('ANVIL_RUNTIME_PROPOSALS', 'RUNTIME_PROPOSALS_ENABLED', 'bool', True, FeatureMeta(key='runtime_proposals', title='运行时改进提案', summary='把角色遇到的运行时问题整理成给人类执行的修复提案。', description='角色遇到 skill 加载失败、MCP 连不上、runtime 配置/超时等自己不能改的问题时，生成带证据和修复建议的 Markdown 提案。默认开启：只生成提案，不会自动应用；角色只能建 draft/追加证据，流转和导出由 human 完成。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='runtime proposals enabled'),
    _f('ANVIL_RUNTIME_PROPOSAL_DETECTOR', 'RUNTIME_PROPOSAL_DETECTOR', 'bool', False, FeatureMeta(key='runtime_proposal_detector', title='运行时提案自动检测', summary='系统巡检员：扫描运行时健康和失败 run，自动创建 draft。', description='定期检查 runtime 是否 missing/unhealthy，以及超时/启动失败/上下文溢出的 run，自动创建 draft 并附证据。不会改运行时、审批或推进生命周期。默认关闭：运行时不稳定时可能一次生成很多 draft；当前只覆盖这几类信号，其他问题仍靠角色/人工提案。', category='evolution'), owner='rsi', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='runtime proposal detector'),
    _e('ANVIL_KNOWLEDGE_MIN_SCORE', 'ANVIL_KNOWLEDGE_MIN_SCORE', 'KNOWLEDGE_MIN_SCORE', 'float', 0.05, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='Phase 3：检索最低分 + 单任务上下文预算（0=关闭，按模型窗口 CIC 阈值）。 基线校准：BM25/元数据重排后的分数偏低；0.05 只过滤明显噪声，保留精确关键词命中。'),
    _e('ANVIL_TASK_CONTEXT_BUDGET_TOKENS', 'ANVIL_TASK_CONTEXT_BUDGET_TOKENS', 'TASK_CONTEXT_BUDGET_TOKENS', 'int', 200000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='task context budget tokens'),
    _e('ANVIL_KNOWLEDGE_CATALOG_TTL', 'ANVIL_KNOWLEDGE_CATALOG_TTL', 'KNOWLEDGE_CATALOG_TTL', 'float', 30.0, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='knowledge catalog ttl'),
    _e('ANVIL_KNOWLEDGE_CATALOG_MAX_REPOS', 'ANVIL_KNOWLEDGE_CATALOG_MAX_REPOS', 'KNOWLEDGE_CATALOG_MAX_REPOS', 'int', 200, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='knowledge catalog max repos'),
    _e('ANVIL_KNOWLEDGE_CINDY_MODE', 'ANVIL_KNOWLEDGE_CINDY_MODE', 'KNOWLEDGE_CINDY_MODE', 'choice', 'tagless', choices=('tagless', 'always', 'off'), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='tagless：无 tags 的任务走 Cindy；always：所有新任务都走；off：只做确定性匹配。'),
    _e('ANVIL_KNOWLEDGE_TASKLESS_SCOPE', 'ANVIL_KNOWLEDGE_TASKLESS_SCOPE', 'KNOWLEDGE_TASKLESS_SCOPE', 'choice', 'all', choices=('all', 'shared'), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='无任务上下文（reminder/直聊）的知识范围：all（现状）或 shared。'),
    _f('ANVIL_DAILY_REVIEW', 'DAILY_REVIEW_ENABLED', 'bool', True, FeatureMeta(key='daily_review', title='自动每日复盘（v1.87）', summary='为所有启用角色自动创建并触发每日复盘 reminder。', description='开启（默认）：新建/回填角色时自动维护一条每日 09:00 复盘 reminder，并在到期时创建唤醒。关闭：不再自动创建复盘 reminder；已存在的自动复盘 reminder 到期时只推进下次触发时间、不创建 Run，并写跳过审计。用于整体回滚自动复盘。', category='context'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.87 #365 每日复盘活动门控。整体开关关闭后不再自动创建复盘 reminder； 活动门控关闭后恢复「每天固定触发」的旧行为。lookback 内没有任何 Run/活动/笔记时，自动复盘 reminder 只推进 next_fire_at，不创建 Run。'),
    _f('ANVIL_DAILY_REVIEW_ACTIVITY_GATE', 'DAILY_REVIEW_ACTIVITY_GATE', 'bool', True, FeatureMeta(key='daily_review_activity_gate', title='每日复盘活动门控（v1.87）', summary='角色最近 lookback 内无 Run/活动/笔记时跳过当次每日复盘。', description='开启（默认）：每日复盘 reminder 仍为所有启用角色创建；触发时若角色在最近 24 小时（ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS 可调）内没有任何 Run、活动或笔记，则跳过本次唤醒，只推进 next_fire_at 并写 reminder.daily_review_skipped 审计。自动复盘自身的 Run 不算活动；用户自定义 prompt 的 reminder 不受门控。关闭：恢复每天固定触发。', category='context'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='daily review activity gate'),
    _e('ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS', 'ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS', 'DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS', 'float', 24.0, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='daily review activity lookback hours'),
    _f('ANVIL_AUX_FRESH_CONTEXT', 'AUX_FRESH_CONTEXT', 'bool', True, FeatureMeta(key='aux_fresh_context', title='后台 Run 独立 aux 上下文（v1.87）', summary='每日复盘、提醒、lesson/note 补齐等无任务 Run 各自使用 aux:<run_id> 短会话。', description='开启（默认）：无任务 aux Run 分配独立的 __global__::stage::aux:<run_id> 上下文槽，不再续跑共享的 __global__ 长会话；每次分配写 context.aux_slot_allocated 审计。关闭：aux 调用方回退到旧 __global__ 槽，行为与 v1.86 一致。RSI 反思使用自己的 __rsi_reflect__ 槽，不受此开关影响。', category='context'), owner='context', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.87 #364 无任务 aux Run 使用独立的 aux:<run_id> 会话槽，不再续跑 几个月未更换的 __global__ 会话（每日复盘、提醒、lesson/note 补齐）。 关闭后 aux 调用方回退到旧 __global__ 槽；默认开启，可一键回滚。'),
    _f('ANVIL_CHANNEL_KNOWLEDGE', 'CHANNEL_KNOWLEDGE_ENABLED', 'bool', False, FeatureMeta(key='channel_knowledge', title='频道知识注入', summary='让绑定频道的任务在上下文与规划阶段读取频道知识。', description='开启后：绑定频道的任务在 CIC 和规划阶段会读取该频道已批准的频道知识。关闭后：频道知识仍可创建、审批和存储，但不会进入任务上下文。', category='knowledge'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='v1.30 频道/任务知识作用域。频道知识默认关闭，先按试点指标验证。'),
    _e('ANVIL_CHANNEL_KNOWLEDGE_CIC_CHARS', 'ANVIL_CHANNEL_KNOWLEDGE_CIC_CHARS', 'CHANNEL_KNOWLEDGE_CIC_CHARS', 'int', 1200, choices=(), owner='knowledge', scope='process', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='channel knowledge cic chars'),
    _f('ANVIL_TASK_KNOWLEDGE', 'TASK_KNOWLEDGE_ENABLED', 'bool', True, FeatureMeta(key='task_knowledge', title='任务知识注入', summary='把当前任务的任务共享知识注入角色上下文。', description='开启后：当前任务的任务共享知识会进入 CIC / one-shot 上下文，任务参与角色可读写。关闭后：已有任务知识保留，但不再注入新上下文；写入与审批数据不受影响。', category='knowledge'), owner='knowledge', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='task knowledge enabled'),
    _f('ANVIL_TASK_WORKSPACE', 'TASK_WORKSPACE_ENABLED', 'bool', True, FeatureMeta(key='task_workspace', title='任务独立工作空间', summary='每个任务使用独立目录，隔离代码、产物和任务级知识草稿。', description='开启后：每个任务使用独立 data/task-workspaces/<task-id>/，代码、产物和任务级知识草稿互不串扰。关闭后：回退角色 home，多个任务共享目录和投影文件。仅影响后续新任务/新 run，已有工作空间不会删除。', category='workspace'), owner='task', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='Phase 0：任务工作空间 / 延迟投影 / 上下文清单 / 角色准则。'),
    _e('ANVIL_TASK_WORKSPACE_RETENTION_DAYS', 'ANVIL_TASK_WORKSPACE_RETENTION_DAYS', 'TASK_WORKSPACE_RETENTION_DAYS', 'int', 30, choices=(), owner='task', scope='process', consumer='anvil.services.task_workspace', test='tests/test_config_registry.py', summary='task workspace retention days'),
    _f('ANVIL_TASK_WORKSPACE_CLEANUP', 'TASK_WORKSPACE_CLEANUP_ENABLED', 'bool', True, FeatureMeta(key='task_workspace_cleanup', title='工作空间自动清理', summary='按保留天数清理已归档任务的工作空间，活跃任务永不清理。', description='开启后：调度器按 ANVIL_TASK_WORKSPACE_RETENTION_DAYS（默认 30 天）清理已归档任务的工作空间；active 任务永不清理。关闭后：不自动删除，磁盘占用会持续增长，需要人工清理。', category='workspace'), owner='task', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='task workspace cleanup enabled'),
    _f('ANVIL_DEFERRED_PROJECTION', 'DEFERRED_PROJECTION', 'bool', True, FeatureMeta(key='deferred_projection', title='延迟投影', summary='持久会话在实际投递前才写 CLAUDE.md，避免任务间互相覆盖。', description='开启后：持久会话在实际投递前才写 CLAUDE.md / .claude，避免任务 B 的投影覆盖正在执行的任务 A。关闭后：回到 run 创建时投影，任务并行时可能出现跨任务文件覆盖，不建议关闭。', category='context'), owner='context', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='deferred projection'),
    _f('ANVIL_CONTEXT_MANIFEST', 'CONTEXT_MANIFEST_ENABLED', 'bool', True, FeatureMeta(key='context_manifest', title='上下文来源清单', summary='记录每次上下文注入了哪些知识、来源和字符数。', description='开启后：每次 CIC 和运行时投影都会记录上下文块（层级、来源 ID、字符数、是否注入、丢弃原因），用于回答“为什么这条知识进入了上下文”以及审计跨任务污染。关闭后：不写清单，少量减少数据库写入，但失去上下文可观测性。', category='context'), owner='context', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='context manifest enabled'),
    _f('ANVIL_PROJECTION_STABLE_ONLY', 'PROJECTION_STABLE_ONLY', 'bool', False, FeatureMeta(key='projection_stable_only', title='冻结 L0 指令前缀', summary='指令文件只保留会话内稳定的 L0 前缀，易变知识改由消息投递。', description='开启后：工作区指令文件（CLAUDE.md/AGENTS.md）的 managed block 只写入系统提示、职责、instruction、工作流与角色准则等会话内稳定内容；任务/频道/主题知识、笔记、共享经验与任务正文改为通过 Context Packet 与唤醒增量投递，保证 prompt cache 前缀字节稳定。无任务后台 Run 不再把整段 prompt 抄进指令文件。关闭后：恢复旧的完整投影。', category='context'), owner='context', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='#363：工作区指令文件只写 L0 稳定前缀（系统提示/职责/instruction/workflow/原则）， 易变的任务/频道/主题知识、笔记、经验与任务正文改由 Context Packet 与唤醒增量投递， 保证 prompt cache 前缀在会话内字节稳定。默认关闭（保守上线），关闭即恢复旧投影。'),
    _f('ANVIL_RECITATION', 'RECITATION_ENABLED', 'bool', False, FeatureMeta(key='recitation', title='唤醒进度便签（v1.87）', summary='每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件）。', description='开启：冷唤醒与热唤醒增量末尾都会注入 5 行进度便签，内容由任务/工作流持久状态确定性重建，并写入 notes 存储（kind=recitation），因此轮换或换会话后仍可恢复，不必重新探索。便签不计入知识检索，不会重复注入。关闭（默认）：唤醒布局与 v1.86 一致，用于一键回滚；可用环境变量 ANVIL_RECITATION=1/0 设置默认值。', category='context'), owner='context', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='#377：每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件）， 并从任务状态重建后写入 notes 存储，使轮换/换会话后仍可恢复。默认关闭（先 shadow）；设 ANVIL_RECITATION=1 开启，设为 0 即回退到 v1.86 的唤醒布局。'),
    _e('ANVIL_CONTEXT_PACKET_DEDUPE', 'ANVIL_CONTEXT_PACKET_DEDUPE', 'CONTEXT_PACKET_DEDUPE', 'bool', True, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='#373：冷包投递时投影只写 L0 稳定层，并在包内跳过投影已注入的原则；reply 触发消息只保留在阶段输入里。设为 0 可回退到旧投影 + 完整包。'),
    _f('ANVIL_JIT_MEMORY_TIERS', 'JIT_MEMORY_TIERS', 'bool', False, FeatureMeta(key='jit_memory_tiers', title='JIT 知识检索 + 记忆分层（v1.87）', summary='notes/lessons/频道/任务/主题知识改为 L0–L3 分层与 top-k 指针注入。', description='开启：L0 常驻合同永不裁剪；L1 每次唤醒工作集（前次摘要、未读、决策/阻塞、top-3 笔记）≤2K token；L2 每个来源只给 top-3 条、每条 ≤300 token，并附文件/检索命令指针；L3 归档（完整日志/动作）只给指针，绝不批量注入。零相关命中时只保留知识索引与搜索命令。Context Manifest 记录每个区块的 tier、来源与字符数。关闭（默认）：恢复 v1.86 的批量注入，用于一键回滚；预算可用 ANVIL_MEMORY_L1_TOKEN_BUDGET、ANVIL_MEMORY_L2_MAX_ITEMS、ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET 调整。', category='context'), owner='context', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='#374：JIT 知识检索 + L0–L3 记忆分层。开启后 notes/lessons/channel/task/topic 的批量注入改为分层预算：L0 常驻合同、L1 每次唤醒工作集 ≤2K token、L2 每个 来源 top-3 条 ×300 token 并带路径/命令指针、L3 归档只给指针；零相关命中时 只保留知识索引与检索命令。默认关闭（保守上线），关闭即恢复 v1.86 的批量注入。'),
    _e('ANVIL_MEMORY_L1_TOKEN_BUDGET', 'ANVIL_MEMORY_L1_TOKEN_BUDGET', 'MEMORY_L1_TOKEN_BUDGET', 'int', 2000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='memory l1 token budget'),
    _e('ANVIL_MEMORY_L2_MAX_ITEMS', 'ANVIL_MEMORY_L2_MAX_ITEMS', 'MEMORY_L2_MAX_ITEMS', 'int', 3, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='memory l2 max items'),
    _e('ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET', 'ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET', 'MEMORY_L2_ITEM_TOKEN_BUDGET', 'int', 300, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='memory l2 item token budget'),
    _f('ANVIL_LOOP_CARRY_SUMMARY', 'LOOP_CARRY_SUMMARY', 'bool', False, FeatureMeta(key='loop_carry_summary', title='Loop 摘要接力（v1.87）', summary='跨 Cycle 只交接上一 Cycle 同一 Logical Step 的 ≤500 token 摘要与证据指针。', description='开启：每个物理 Slice 仍使用独立的 Native Session，跨 Cycle 不共享完整会话；下一 Cycle 的冷 CIC 只注入上一 Cycle 同一 Logical Step 的摘要、上一 Slice/run 与证据指针，最多 500 token，避免每个 Cycle 重新冷启动，又避免整段会话平方增长。嵌套 Loop 按 canonical loop_item_id/cycle_id 解析，不会借用其它 Loop 的 Cycle。关闭（默认）：恢复 v1.86 的纯冷启动。预算可用 ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS 调整。', category='context'), owner='context', scope='runtime', consumer='anvil.services.features', test='tests/api/test_feature_flags.py', summary='#378：Loop 摘要接力。每个物理 Slice 仍使用独立的 Native Session（跨 Cycle 不共享 完整会话）；开启后，下一 Cycle 的冷 CIC 只注入上一 Cycle **同一 Logical Step** 的 摘要与证据指针（≤500 token），避免每个 Cycle 重新冷启动，又避免整段会话平方增长。 默认关闭（保守上线），关闭即恢复 v1.86 的纯冷启动行为。'),
    _e('ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS', 'ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS', 'LOOP_CARRY_SUMMARY_MAX_TOKENS', 'int', 500, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='loop carry summary max tokens'),
    _e('ANVIL_CONTEXT_HANDOFF_MAX_ITEMS', 'ANVIL_CONTEXT_HANDOFF_MAX_ITEMS', 'CONTEXT_HANDOFF_MAX_ITEMS', 'int', 10, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='恢复会话 handoff 预算：按最新事件反向选取，条目与总字符双上限。'),
    _e('ANVIL_CONTEXT_HANDOFF_MAX_CHARS', 'ANVIL_CONTEXT_HANDOFF_MAX_CHARS', 'CONTEXT_HANDOFF_MAX_CHARS', 'int', 2000, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='context handoff max chars'),
    _e('ANVIL_ROLE_SNAPSHOT_PINNING', 'ANVIL_ROLE_SNAPSHOT_PINNING', 'ROLE_SNAPSHOT_PINNING_ENABLED', 'bool', True, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#337/#484 pinned snapshot read path: every run resolves and records one published snapshot at creation and fails closed if it is missing or its digest does not match. Default on in v1.88.0; set 0 only as a rollback switch. New workflows seal unpublished roles; unpinned is migration-record only.'),
    _e('ANVIL_ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS', 'ANVIL_ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS', 'ROLE_SNAPSHOT_KNOWLEDGE_MAX_ROWS', 'int', 5000, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary="#345: a published snapshot stores a bounded retrieval index of the Role's notes and the shared lessons visible to it. The cap keeps snapshot storage bounded on very large knowledge bases; rows are ordered deterministically and the manifest records whether the index was truncated."),
    _e('ANVIL_ROLE_SNAPSHOT_GC_RETENTION_DAYS', 'ANVIL_ROLE_SNAPSHOT_GC_RETENTION_DAYS', 'ROLE_SNAPSHOT_GC_RETENTION_DAYS', 'int', 30, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#344: published snapshots younger than this retention window are never collected, even with no live reference. Explicit operator GC only; there is no automatic destructive sweep.'),
    _e('ANVIL_ROLE_RUN_HOME_RETENTION_HOURS', 'ANVIL_ROLE_RUN_HOME_RETENTION_HOURS', 'ROLE_RUN_HOME_RETENTION_HOURS', 'int', 24, choices=(), owner='runtime', scope='process', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='#337 per-run materialized snapshot homes are disposable; terminal runs older than this window are swept by the daily reconcile phase so storage stays bounded. A pinned run home can be re-materialized from its snapshot on demand.'),
    _e('ANVIL_MEMORY_PRINCIPLES_MAX_CHARS', 'ANVIL_MEMORY_PRINCIPLES_MAX_CHARS', 'MEMORY_PRINCIPLES_MAX_CHARS', 'int', 2048, choices=(), owner='context', scope='process', consumer='anvil.services.context_engine', test='tests/test_config_registry.py', summary='memory principles max chars'),
    _e('ANVIL_USER_RUNTIMES_DIR', 'ANVIL_USER_RUNTIMES_DIR', 'USER_RUNTIMES_DIR', 'path', '<USER_RUNTIMES_DIR>', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='user runtimes dir'),
    _e('ANVIL_DEFAULT_RUNTIME', 'ANVIL_DEFAULT_RUNTIME', 'DEFAULT_RUNTIME', 'str', 'claude-code', choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='M1 first-class runtime (design: "先只支持最常用的一个").'),
    _e('ANVIL_HOST', 'ANVIL_HOST', 'HOST', 'str', '127.0.0.1', choices=(), owner='platform', scope='process', consumer='anvil.main', test='tests/test_config_registry.py', summary='host'),
    _e('ANVIL_PORT', 'ANVIL_PORT', 'PORT', 'int', 7317, choices=(), owner='platform', scope='process', consumer='anvil.main', test='tests/test_config_registry.py', summary='port'),
    _e('ANVIL_AUTH_TOKEN', 'ANVIL_AUTH_TOKEN', 'AUTH_TOKEN', 'str', '', choices=(), owner='platform', scope='process', consumer='anvil.main', test='tests/test_config_registry.py', summary='鉴权轻校验 token（P3#13）：设置后要求 X-Anvil-Session 匹配；留空则仅要求存在头（M1）。'),
    _e('ANVIL_AUTH_TOKEN_FILE', 'ANVIL_AUTH_TOKEN_FILE', 'AUTH_TOKEN_FILE', 'path', '<DATA_DIR>/auth-token', choices=(), owner='platform', scope='process', consumer='anvil.main', test='tests/test_config_registry.py', summary='auth token file'),
    _e('ANVIL_MODEL_CONTEXT_WINDOWS', 'ANVIL_MODEL_CONTEXT_WINDOWS', 'MODEL_CONTEXT_WINDOWS', 'json', {}, choices=(), owner='context', scope='process', consumer='anvil.services.context_window_policy', test='tests/test_config_registry.py', summary='模型 id → 上下文窗口 JSON 映射'),
    _e('ANVIL_ONBOARDING', 'ANVIL_ONBOARDING', 'ONBOARDING', 'bool', True, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='onboarding 开关；ANVIL_ONBOARDING=0 关闭'),
    _e('ANVIL_TEST_AUTH', 'ANVIL_TEST_AUTH', 'TEST_AUTH', 'bool', False, choices=(), owner='platform', scope='process', consumer='anvil.config', test='tests/test_config_registry.py', summary='测试鉴权旁路；ANVIL_TEST_AUTH=1 开启'),
    _e('ANVIL_PROFILE', 'ANVIL_PROFILE', 'ACTIVE_PROFILE', 'choice', 'interactive', choices=('interactive', 'autonomous', 'ci'), owner='platform', scope='process', consumer='anvil.config_registry', test='tests/test_config_registry.py', summary='配置档：interactive | autonomous | ci'),
    _e('ANVIL_AGENT_SLUG', 'ANVIL_AGENT_SLUG', 'AGENT_SLUG', 'str', '', choices=(), owner='runtime', scope='agent', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='Agent 子进程角色 slug'),
    _e('ANVIL_CHANNEL_ROOT', 'ANVIL_CHANNEL_ROOT', 'CHANNEL_ROOT', 'path', '<CHANNELS_DIR>', choices=(), owner='knowledge', scope='agent', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='Agent 子进程频道知识根目录'),
    _e('ANVIL_ENDPOINT', 'ANVIL_ENDPOINT', 'ENDPOINT', 'str', '', choices=(), owner='platform', scope='agent', consumer='anvil.agentcli', test='tests/test_config_registry.py', summary='Agent 子进程访问后端地址'),
    _e('ANVIL_EVAL_KEY', 'ANVIL_EVAL_KEY', 'EVAL_KEY', 'str', '', choices=(), owner='rsi', scope='agent', consumer='anvil.services.eval_runner', test='tests/test_config_registry.py', summary='评估子进程密钥（仅内存注入）'),
    _e('ANVIL_EVAL_MODE', 'ANVIL_EVAL_MODE', 'EVAL_MODE', 'bool', False, choices=(), owner='rsi', scope='agent', consumer='anvil.services.eval_runner', test='tests/test_config_registry.py', summary='评估子进程标记'),
    _e('ANVIL_HUMAN_TOKEN', 'ANVIL_HUMAN_TOKEN', 'HUMAN_TOKEN', 'str', '', choices=(), owner='platform', scope='agent', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='人类 token 子进程覆盖（调试用）'),
    _e('ANVIL_KNOWLEDGE_ROOT', 'ANVIL_KNOWLEDGE_ROOT', 'KNOWLEDGE_ROOT', 'path', '<KNOWLEDGE_REPOS_DIR>', choices=(), owner='knowledge', scope='agent', consumer='anvil.services.knowledge', test='tests/test_config_registry.py', summary='Agent 子进程主题知识根目录'),
    _e('ANVIL_PLANNING_EVAL_DIR', 'ANVIL_PLANNING_EVAL_DIR', 'PLANNING_EVAL_DIR', 'path', '<DATA_DIR>/planning-eval', choices=(), owner='workflow', scope='process', consumer='anvil.services.planning_eval', test='tests/test_config_registry.py', summary='规划评估状态目录'),
    _e('ANVIL_ROLE_HOME', 'ANVIL_ROLE_HOME', 'ROLE_HOME', 'path', '<AGENTS_DIR>/<role>', choices=(), owner='runtime', scope='agent', consumer='anvil.services.runtime', test='tests/test_config_registry.py', summary='Agent 子进程角色 home'),
    _e('ANVIL_RUN_ID', 'ANVIL_RUN_ID', 'RUN_ID', 'str', '', choices=(), owner='runtime', scope='agent', consumer='anvil.agentcli', test='tests/test_config_registry.py', summary='Agent 子进程 run id'),
    _e('ANVIL_SANDBOX_CANARY', 'ANVIL_SANDBOX_CANARY', 'SANDBOX_CANARY', 'bool', False, choices=(), owner='sandbox', scope='agent', consumer='anvil.sandbox.canary', test='tests/test_config_registry.py', summary='沙箱 canary 探测标记'),
    _e('ANVIL_SANDBOX_SKIP_IMAGE_BUILD', 'ANVIL_SANDBOX_SKIP_IMAGE_BUILD', 'SANDBOX_SKIP_IMAGE_BUILD', 'bool', False, choices=(), owner='sandbox', scope='process', consumer='anvil.sandbox.backends.docker', test='tests/test_sandbox_docker.py', summary='跳过严格档工具链镜像自动构建'),
    _e('ANVIL_SESSION', 'ANVIL_SESSION', 'SESSION', 'str', '', choices=(), owner='platform', scope='agent', consumer='anvil.agentcli', test='tests/test_config_registry.py', summary='Agent 子进程会话 token'),
    _e('ANVIL_SKIP_FULL_COPY', 'ANVIL_SKIP_FULL_COPY', 'SKIP_FULL_COPY', 'bool', False, choices=(), owner='sandbox', scope='agent', consumer='anvil.sandbox.jobs', test='tests/test_sandbox_jobs.py', summary='沙箱任务跳过完整副本'),
    _e('ANVIL_TASK_ID', 'ANVIL_TASK_ID', 'TASK_ID', 'str', '', choices=(), owner='runtime', scope='agent', consumer='anvil.agentcli', test='tests/test_config_registry.py', summary='Agent 子进程任务 id'),
    _e('ANVIL_TOKEN', 'ANVIL_TOKEN', 'TOKEN', 'str', '', choices=(), owner='platform', scope='agent', consumer='anvil.agentcli', test='tests/test_config_registry.py', summary='Agent 子进程角色会话 token'),
    _e('ANVIL_TOKEN_FILE', 'ANVIL_TOKEN_FILE', 'TOKEN_FILE', 'path', '', choices=(), owner='platform', scope='process', consumer='anvil.agentcli', test='tests/test_config_registry.py', summary='角色 token 文件覆盖（CLI）'),
    _e('ANVIL_BIN', 'ANVIL_BIN', 'BIN', 'path', 'anvil', choices=(), owner='platform', scope='test', consumer='anvil.agentcli', test='tests/cli/test_cli_contract.py', summary='CLI 契约测试使用的 anvil 可执行文件'),
    _e('ANVIL_COLLAB_EVAL_CMD', 'ANVIL_COLLAB_EVAL_CMD', 'COLLAB_EVAL_CMD', 'str', '', choices=(), owner='platform', scope='test', consumer='tests.test_collaboration_eval', test='tests/test_collaboration_eval.py', summary='模型协作评测命令（仅在显式设置时运行）'),
    _e('ANVIL_PERF', 'ANVIL_PERF', 'PERF', 'bool', False, choices=(), owner='platform', scope='test', consumer='tests.test_historical_fixture', test='tests/test_historical_fixture.py', summary='性能门禁开关（ANVIL_PERF=1）'),
    _e('ANVIL_FLAKY_MANIFEST', 'ANVIL_FLAKY_MANIFEST', 'FLAKY_MANIFEST', 'path', 'contracts/flaky_tests.json', choices=(), owner='platform', scope='test', consumer='scripts.flaky_governance', test='tests/test_config_registry.py', summary='CI flaky quarantine manifest path override'),
    _e('ANVIL_SANDBOX_IT', 'ANVIL_SANDBOX_IT', 'SANDBOX_IT', 'bool', False, choices=(), owner='sandbox', scope='test', consumer='tests.test_sandbox_docker', test='tests/test_sandbox_docker.py', summary='Docker 严格档集成测试开关（ANVIL_SANDBOX_IT=1）'),
    _e('ANVIL_VERIFY_CLAUDE_BIN', 'ANVIL_VERIFY_CLAUDE_BIN', 'VERIFY_CLAUDE_BIN', 'path', 'claude', choices=(), owner='platform', scope='test', consumer='scripts.verify_subagent_hint', test='tests/test_config_registry.py', summary='真实运行时验证脚本的 CLI 路径'),
    _e('ANVIL_VERIFY_KEEP', 'ANVIL_VERIFY_KEEP', 'VERIFY_KEEP', 'bool', False, choices=(), owner='platform', scope='test', consumer='scripts.verify_subagent_hint', test='tests/test_config_registry.py', summary='真实运行时验证脚本保留临时目录'),
    _e('ANVIL_VERIFY_MODEL', 'ANVIL_VERIFY_MODEL', 'VERIFY_MODEL', 'str', '', choices=(), owner='platform', scope='test', consumer='scripts.verify_subagent_hint', test='tests/test_config_registry.py', summary='真实运行时验证脚本模型别名'),
    _e('ANVIL_VERIFY_TIMEOUT', 'ANVIL_VERIFY_TIMEOUT', 'VERIFY_TIMEOUT', 'int', 240, choices=(), owner='platform', scope='test', consumer='scripts.verify_subagent_hint', test='tests/test_config_registry.py', summary='真实运行时验证脚本超时（秒）'),)


# ---------------------------------------------------------------------------
# Removed shadow / no-op / deprecated switches (rejected with a migration hint)
# ---------------------------------------------------------------------------

REMOVED_ENTRIES: tuple[RemovedEntry, ...] = (
    RemovedEntry(
        "ANVIL_DISPATCH_CIRCUIT_BREAKER", "DISPATCH_CIRCUIT_BREAKER",
        "removed in v1.88.0: dispatch circuit decisions are always enforced "
        "(provider quota/rate-limit and transient task/role circuits). Delete "
        "the variable and the persisted feature.dispatch_circuit_breaker row."),
    RemovedEntry(
        "ANVIL_INTERRUPT_POLICY_MENTION_ENFORCE", "INTERRUPT_POLICY_MENTION_ENFORCE",
        "removed in v1.88.0: L2 mention interrupt governance is always on "
        "(non-gating help becomes notify/local recovery/peer negotiation; L1 "
        "gates never downgrade). Delete the variable."),
    RemovedEntry(
        "ANVIL_INTERRUPT_POLICY_REPLAN_ENFORCE", "INTERRUPT_POLICY_REPLAN_ENFORCE",
        "removed in v1.88.0: L2 replan interrupt governance is always on "
        "(reversible retries stay local; weakening replans stay human gates). "
        "Delete the variable."),
    RemovedEntry(
        "ANVIL_INTERRUPT_POLICY_REVISION_ENFORCE", "INTERRUPT_POLICY_REVISION_ENFORCE",
        "removed in v1.88.0: L2 workflow-revision interrupt governance is "
        "always on (local replan handles pure appends; destructive changes "
        "stay human gates). Delete the variable."),
    RemovedEntry(
        "ANVIL_INTERRUPT_POLICY_SLICE_DECISION_ENFORCE", "INTERRUPT_POLICY_SLICE_DECISION_ENFORCE",
        "removed in v1.88.0: this switch was a deprecated no-op; --decision is "
        "always an L1 human gate. Delete the variable."),
    RemovedEntry(
        "ANVIL_ROLE_RSI_EVALUATION", "ROLE_RSI_EVALUATION",
        "removed in v1.88.0: compatibility no-op; evaluation follows the RSI "
        "master switch and auto-enqueue is controlled by ANVIL_ROLE_RSI_EVAL_AUTO. "
        "Delete the variable and the persisted feature.role_rsi_evaluation row."),
    RemovedEntry(
        "ANVIL_ROLE_RSI_REPLAY_L2", "ROLE_RSI_REPLAY_L2",
        "removed in v1.88.0: reserved no-op switch; hidden replay evaluation "
        "is controlled by ANVIL_ROLE_RSI_EVAL_AUTO. Delete the variable and "
        "the persisted feature.role_rsi_replay_l2 row."),
    RemovedEntry(
        "ANVIL_HUMAN_TODO_WRITE", "HUMAN_TODO_WRITE",
        "removed in v1.88.0: no-op test switch (never read by the backend). "
        "Delete the variable."),
    RemovedEntry(
        "ANVIL_ACCEPTANCE_STEP", "ACCEPTANCE_STEP_ENABLED",
        "removed in v1.88.0 (#481): accepts_task dual path is removed; "
        "acceptance is unified as independent verifier acceptance + human "
        "final review. Delete the variable and the persisted "
        "feature.acceptance_step row."),
    RemovedEntry(
        "ANVIL_CONTEXT_PACKET_V18X", "CONTEXT_PACKET_V18X",
        "removed in v1.88.0 (#494): v1.8x Context Packet is the only context "
        "collection path; the compatibility no-op switch was removed. "
        "Delete the variable."),
    RemovedEntry(
        "ANVIL_CONTEXT_ASSEMBLER_V2", "CONTEXT_ASSEMBLER_V2",
        "removed in v1.88.0 (#494): compatibility no-op; the canonical "
        "Context Packet replaced the legacy CIC/WakePacket fallback. "
        "Delete the variable."),
    RemovedEntry(
        "ANVIL_WARM_DELTA_GENERIC", "WARM_DELTA_GENERIC",
        "removed in v1.88.0 (#494): compatibility no-op; generic warm wakes "
        "always use the canonical delta delivery path. Delete the variable."),
    RemovedEntry(
        "ANVIL_CHANNEL_KNOWLEDGE_PLANNING_CHARS",
        "CHANNEL_KNOWLEDGE_PLANNING_CHARS",
        "removed in v1.88.0 (#494): unused dead config (no runtime consumer). "
        "Delete the variable."),
)

REMOVED_FEATURE_KEYS: dict[str, str] = {
    "dispatch_circuit_breaker": (
        "removed in v1.88.0: dispatch circuit decisions are always enforced; "
        "delete the feature.dispatch_circuit_breaker setting."),
    "role_rsi_evaluation": (
        "removed in v1.88.0: compatibility no-op; delete the "
        "feature.role_rsi_evaluation setting."),
    "role_rsi_replay_l2": (
        "removed in v1.88.0: reserved no-op; delete the "
        "feature.role_rsi_replay_l2 setting."),
    "acceptance_step": (
        "removed in v1.88.0 (#481): accepts_task dual path is removed; "
        "delete the feature.acceptance_step setting."),
    "clarify_ledger_ui": (
        "removed legacy UI switch: clarification ledger details are always "
        "available; delete the feature.clarify_ledger_ui setting."),
}

_BY_ENV: dict[str, ConfigEntry] = {e.env: e for e in ENTRIES if e.env}
_BY_ATTR: dict[str, ConfigEntry] = {e.attr: e for e in ENTRIES}
_BY_KEY: dict[str, ConfigEntry] = {e.key: e for e in ENTRIES}
for _entry in ENTRIES:
    assert _entry.owner and _entry.scope and _entry.consumer and _entry.test, _entry
_BY_ENV_REMOVED: dict[str, RemovedEntry] = {r.env: r for r in REMOVED_ENTRIES}

# Profile overrides are raw environment-style strings so config.py keeps one
# parser per value. Explicit environment variables always win over a profile.
PROFILES: dict[str, dict[str, str]] = {
    PROFILE_INTERACTIVE: {},
    PROFILE_AUTONOMOUS: {
        "ANVIL_AUTO_DISPATCH": "1",
        "ANVIL_AUTO_HEAL": "1",
        "ANVIL_AUTO_RECOVER": "1",
        "ANVIL_RUN_AUTO_RECOVER": "1",
        "ANVIL_HITL_SELF_HEAL_ENABLED": "1",
        "ANVIL_CLARIFY_ORPHAN_RECOVERY": "1",
        "ANVIL_DAILY_REVIEW": "1",
        "ANVIL_JIT_MEMORY_TIERS": "1",
        "ANVIL_LOOP_CARRY_SUMMARY": "1",
        "ANVIL_RECITATION": "1",
        "ANVIL_PROJECTION_STABLE_ONLY": "1",
        "ANVIL_LESSON_RETRIEVAL_MODE": "relevance",
        "ANVIL_LESSON_CONSOLIDATION_MODE": "enforce",
        "ANVIL_LESSON_CONSOLIDATION_ENFORCE": "1",
        "ANVIL_RUN_TOKEN_BUDGET_MODE": "enforce",
        "ANVIL_STEP_TOKEN_BUDGET_MODE": "enforce",
        "ANVIL_RUNTIME_PROPOSAL_DETECTOR": "1",
        "ANVIL_DISPATCH_AUTO_FROM_MENTION": "1",
    },
    PROFILE_CI: {
        "ANVIL_SANDBOX": "host-unsafe",
        "ANVIL_SANDBOX_ENABLED": "0",
        "ANVIL_BACKUP": "0",
        "ANVIL_HISTORY_RETENTION": "0",
        "ANVIL_HISTORY_RETENTION_VACUUM": "0",
        "ANVIL_HISTORY_RETENTION_ANALYZE": "0",
        "ANVIL_DAILY_REVIEW": "0",
        "ANVIL_AUTO_HEAL": "0",
        "ANVIL_AUTO_DISPATCH": "0",
        "ANVIL_KNOWLEDGE_BINDING_MODE": "off",
        "ANVIL_ROLE_EVALUATION": "0",
        "ANVIL_ROLE_EVALUATION_UI": "0",
        "ANVIL_ROLE_EVALUATION_HUMAN": "0",
        "ANVIL_ROLE_EVALUATION_RSI_EVIDENCE": "0",
        "ANVIL_CLEANER": "0",
        "ANVIL_PERSISTENT_RUNTIME": "0",
        "ANVIL_LOG_LEVEL": "WARNING",
        "ANVIL_SCHEDULER_INTERVAL": "1.0",
    },
}

PROFILE_NOTES: dict[str, str] = {
    PROFILE_INTERACTIVE: "本地交互默认档：保守、可回滚，与历史默认值一致。",
    PROFILE_AUTONOMOUS: (
        "无人值守执行档：自动派发/恢复/自愈、上下文 v1.8x/分层记忆/摘要接力、"
        "经验 relevance 检索与自动整合、预算 enforce。"),
    PROFILE_CI: (
        "CI/测试档：关闭沙箱、备份、历史清理、自动派发/自愈/每日复盘与评估 UI，"
        "使用确定性短调度间隔与 WARNING 日志。"),
}

for _profile, _overrides in PROFILES.items():
    for _name in _overrides:
        if _name not in _BY_ENV:
            raise ConfigValidationError(
                [f"profile {_profile!r} references unregistered key {_name}"])

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


REGISTRY = ENTRIES
ALL_ENTRIES = ENTRIES


def profiles() -> tuple[str, ...]:
    return tuple(PROFILES)


def entries() -> tuple[ConfigEntry, ...]:
    return ENTRIES


def feature_entries() -> tuple[ConfigEntry, ...]:
    return tuple(e for e in ENTRIES if e.feature is not None)


FEATURE_ENTRIES = feature_entries()


def config_entries() -> tuple[ConfigEntry, ...]:
    return tuple(e for e in ENTRIES if e.feature is None)


CONFIG_ENTRIES = config_entries()


def removed_entries() -> tuple[RemovedEntry, ...]:
    return REMOVED_ENTRIES


def get(key: str) -> ConfigEntry | None:
    """Look up by flag key, environment variable name, or config attribute."""
    return _BY_KEY.get(key) or _BY_ENV.get(key) or _BY_ATTR.get(key)


def entry_for_env(name: str) -> ConfigEntry | None:
    return _BY_ENV.get(name)


def entry_for_attr(attr: str) -> ConfigEntry | None:
    return _BY_ATTR.get(attr)


def entry_for_flag(flag_key: str) -> ConfigEntry | None:
    entry = _BY_KEY.get(flag_key)
    return entry if entry and entry.feature else None


def active_profile(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    raw = str(env.get(PROFILE_ENV, PROFILE_INTERACTIVE) or PROFILE_INTERACTIVE)
    profile = raw.strip().lower()
    if profile not in PROFILES:
        raise ConfigValidationError([
            f"{PROFILE_ENV}={raw!r} is not a known profile; choose one of "
            f"{', '.join(PROFILES)}"
        ])
    return profile


def profile_override(profile: str, name: str) -> str | None:
    overrides = PROFILES.get(profile)
    if overrides is None:
        raise ConfigValidationError([
            f"unknown profile {profile!r}; choose one of {', '.join(PROFILES)}"
        ])
    return overrides.get(name)


def encode_default(entry: ConfigEntry) -> str:
    value = entry.default
    if entry.kind == "bool":
        return "1" if value else "0"
    if entry.kind in ("csv_int", "csv_float", "csv_str"):
        return ",".join(str(v) for v in value)
    if entry.kind == "json":
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def default_for(profile: str, name: str) -> str:
    """Raw default string for ``name`` under ``profile``."""
    entry = _BY_ENV.get(name)
    if entry is None:
        raise KeyError(name)
    override = profile_override(profile, name)
    if override is not None:
        return override
    return encode_default(entry)


def _validate_value(entry: ConfigEntry, raw: str) -> str | None:
    value = raw.strip() if entry.kind != "str" else raw
    if entry.kind == "bool":
        if value.lower() not in _TRUE_VALUES | _FALSE_VALUES:
            return (f"{entry.env}={raw!r} is not a boolean; use one of "
                    f"1/0, true/false, yes/no, on/off")
    elif entry.kind == "int":
        try:
            int(value)
        except ValueError:
            return f"{entry.env}={raw!r} is not an integer"
    elif entry.kind == "float":
        try:
            float(value)
        except ValueError:
            return f"{entry.env}={raw!r} is not a number"
    elif entry.kind == "choice":
        allowed = {c.lower() for c in entry.choices}
        if value.lower() not in allowed:
            return (f"{entry.env}={raw!r} is not a valid choice; choose one of "
                    f"{', '.join(entry.choices)}")
    elif entry.kind == "json":
        try:
            parsed = json.loads(raw)
        except ValueError:
            return f"{entry.env}={raw!r} is not valid JSON"
        if not isinstance(parsed, dict):
            return f"{entry.env}={raw!r} must be a JSON object"
    elif entry.kind == "csv_int":
        try:
            [int(part) for part in value.split(",") if part.strip()]
        except ValueError:
            return f"{entry.env}={raw!r} must be comma-separated integers"
    elif entry.kind == "csv_float":
        try:
            [float(part) for part in value.split(",") if part.strip()]
        except ValueError:
            return f"{entry.env}={raw!r} must be comma-separated numbers"
    return None


def validate_env(environ: Mapping[str, str] | None = None) -> str:
    """Validate environment keys/values and return the active profile.

    Unknown ``ANVIL_*`` keys, removed switches, invalid profiles and malformed
    values fail closed with an actionable error. Non-``ANVIL_*`` variables are
    ignored.
    """
    env = dict(os.environ if environ is None else environ)
    problems: list[str] = []
    try:
        profile = active_profile(env)
    except ConfigValidationError as exc:
        problems.extend(exc.problems)
        profile = PROFILE_INTERACTIVE

    known = set(_BY_ENV) | {PROFILE_ENV}
    for name in sorted(env):
        if not name.startswith("ANVIL_"):
            continue
        if name in _BY_ENV_REMOVED:
            problems.append(f"{name}: {_BY_ENV_REMOVED[name].migration}")
            continue
        if name not in known:
            suggestion = difflib.get_close_matches(name, sorted(known), n=3, cutoff=0.55)
            hint = f"; did you mean {', '.join(suggestion)}?" if suggestion else (
                "; register it in anvil.config_registry or remove it")
            problems.append(f"unknown configuration key {name}{hint}")
            continue
        entry = _BY_ENV[name]
        raw = env[name]
        if name == PROFILE_ENV:
            continue  # validated above
        if entry.env in (entry.env,):
            error = _validate_value(entry, raw)
            if error:
                problems.append(error)

    if problems:
        raise ConfigValidationError(problems)
    return profile


def render_config_doc() -> str:
    """Render the operator reference (``docs/CONFIG.md``) from this registry."""
    lines = [
        "<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->",
        "<!-- Source: dev/backend/anvil/config_registry.py -->",
        "<!-- Regenerate: python dev/scripts/gen_config_docs.py -->",
        "",
        "# CONFIG — Anvil 配置与功能开关参考",
        "",
        "本文件由 typed 配置注册表 `dev/backend/anvil/config_registry.py` 生成。"
        "所有 `ANVIL_*` 环境变量与功能开关必须在此登记；启动时未知/已移除/格式错误的键会失败关闭。",
        "",
        "取值优先级：显式环境变量 > profile 覆盖 > registry 默认值。",
        "",
        "## Profiles / 配置档",
        "",
        "通过 `ANVIL_PROFILE` 选择配置档（默认 `interactive`）：",
        "",
        "| Profile | 说明 | 覆盖项数 |",
        "|---|---|---|",
    ]
    for name in PROFILES:
        lines.append(
            f"| `{name}` | {_md(PROFILE_NOTES[name])} | {len(PROFILES[name])} |")
    lines += ["", "各配置档覆盖项：", ""]
    lines += ["| Profile | 环境变量 | 原始值 | 说明 |", "|---|---|---|---|"]
    for name, overrides in PROFILES.items():
        if not overrides:
            lines.append(f"| `{name}` | — | — | 使用 registry 默认值 |")
            continue
        for env_name, raw in overrides.items():
            entry = _BY_ENV.get(env_name)
            summary = entry.summary if entry else ""
            lines.append(
                f"| `{name}` | `{env_name}` | `{_md(raw)}` | {_md(summary)} |")
    lines += [
        "",
        "## Environment configuration / 环境变量（runtime configuration）",
        "",
        "| 环境变量 | 配置属性 | 类型 | 默认值 | 作用域 | Owner | Consumer | Test | 说明 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for entry in sorted(config_entries(), key=lambda e: e.env or e.key):
        lines.append(
            f"| `{entry.env}` | `{entry.attr}` | `{entry.kind}` | "
            f"`{_md(_format_default(entry))}` | `{entry.scope}` | "
            f"`{entry.owner}` | `{entry.consumer}` | `{entry.test}` | "
            f"{_md(entry.summary)} |")
    lines += [
        "",
        "## Runtime feature flags / 功能开关（feature registry）",
        "",
        "功能开关可在「工具治理 → 功能开关」中热切换并持久化到 `settings`；"
        "环境变量只提供默认值。",
        "",
        "| Key | 环境变量 | 默认 | 作用域 | 分类 | Owner | Consumer | Test | 摘要 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for entry in sorted(feature_entries(), key=lambda e: e.feature.key):
        f = entry.feature
        assert f is not None
        lines.append(
            f"| `{f.key}` | `{entry.env}` | `{_md(_format_default(entry))}` | "
            f"`{entry.scope}` | `{f.category}` | `{entry.owner}` | "
            f"`{entry.consumer}` | `{entry.test}` | {_md(f.summary)} |")
    lines += [
        "",
        "## 已移除的 shadow / no-op / deprecated 开关",
        "",
        "以下键在 v1.88.0 已删除；启动校验会拒绝它们并给出迁移提示，"
        "持久化的旧 `feature.*` 覆盖会在启动时安全清理。",
        "",
        "| 环境变量 | 迁移说明 |",
        "|---|---|",
    ]
    for removed in REMOVED_ENTRIES:
        lines.append(f"| `{removed.env}` | {_md(removed.migration)} |")
    lines += ["", "已移除的持久化功能开关：", ""]
    for key, migration in REMOVED_FEATURE_KEYS.items():
        lines.append(f"- `feature.{key}` — {migration}")
    lines.append("")
    return "\n".join(lines)


# Convenient aliases used by docs/tests and older internal notes.
validate = validate_env
validate_config = validate_env
render_markdown = render_config_doc
render_doc = render_config_doc


def _md(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _format_default(entry: ConfigEntry) -> str:
    if entry.kind == "bool":
        return "true" if entry.default else "false"
    if entry.kind in ("csv_int", "csv_float", "csv_str"):
        return ",".join(str(v) for v in entry.default)
    if entry.kind == "json":
        return json.dumps(entry.default, ensure_ascii=False, sort_keys=True)
    return str(entry.default)

