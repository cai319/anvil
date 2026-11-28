# ADR-0006: 后端重启不是 agent 失败

- **Status**: Accepted
- **Date**: 2026-11-28
- **Deciders**: human owner
- **Related**: ADR-0001, `GLOSSARY.md`, spec issue https://github.com/cai319/anvil/issues/20,
  ticket https://github.com/cai319/anvil/issues/21

## Context

后端在步骤执行期间重启（SIGTERM/SIGINT）会让正在执行的 agent 子进程以 130/143 退出。
此前的补丁在 `process_exit_node` 里把 130/143 一律翻译成 `suspended/system_restart`，
看起来保住了「重启不是失败」，但代价是：

- 后端正常运行、单独 kill 一个 agent 进程（同样是 143）也会被洗成 `system_restart`，
  真正的 agent 失败消失，重试预算不再生效；
- 判定依赖退出码而不是「是否处于干净停机」，语义脆弱；
- 停机窗口内 monitor/reader 仍可能先一步把 run 判成 `failed/agent_exit_143`，
  与随后的 `suspend_active` 竞态，产生假失败并消耗预算。

## Decision

### 1. 用停机标记表达「干净停机」，不用退出码特判

- 删除 130/143 → `system_restart` 的退出码特判。
- 新增进程级停机标记（`anvil.shutdown`）：`begin_shutdown()` 在信号处理
  （uvicorn `Server.handle_exit`）和 lifespan 关闭最前面调用。
- 没打标记时，143/130 仍是 `failed/agent_exit_143` / `failed/agent_exit_130`；
  单进程被 kill 与后端重启因此可区分。

### 2. 让路与挂起分工

- 读取侧让路：`process_exit_node`、daemon reader（`_pump_role_exit`）、
  scheduler `tick_once`/`_monitor` 在有停机标记时不再归类进程退出。
- 挂起归属：活跃 run 由 `runs.suspend_active()` 统一转 `suspended/system_restart`，
  子进程被终止；`ended_at` 为空、`failure_class` 为空、不写失败预算。
- 硬崩溃残留（没来得及挂起）由启动时 `runs.heal_stale_runs()` 收敛为同一挂起语义。
- 自动恢复沿既有上限与退避（`recovery_count`、`RUN_AUTO_RECOVER_MAX_ATTEMPTS`）；
  重启本身不消耗该预算。

### 3. 显式 failure_class 优先

- 泵入的显式 `failure_class`（如 `platform_timeout`、`runtime_env_error`）永远优先，
  即使停机标记已置位也按失败处理，不能被洗成 `system_restart`。

### 4. 外部可见语义

- run 详情/API 暴露 `suspend_kind = "system_restart"`；run 详情文案为
  「后端重启（自动恢复）」，与 `waiting_human`（不自动恢复）区分。

## Consequences

- 「重启不是失败」与「agent 真的失败」不再互相掩盖；失败预算恢复可信。
- 依赖停机标记的正确设置：所有干净停机入口（信号、lifespan、daemon/scheduler shutdown）
  都必须先 `begin_shutdown()`；遗漏会让停机窗口内的退出退化为 `agent_exit_143`。
- 停机标记是进程级状态；同一进程反复创建应用时，启动阶段需 `reset_shutdown()`。
- 测试在 API + scheduler 接缝覆盖：无标记 143/130 → failed、显式失败优先、
  停机挂起 `system_restart`、monitor 早退且不消耗预算。
