# 多 Agent 工作流兼容性检查

每次更改规划、派发、投递、恢复或证据逻辑时，从 v1.89 工作树根目录复跑下列用例。数据库、任务目录和角色目录使用临时数据。测试覆盖 SQLite 和应用代码，进程与模型用本地替身。

| 原有行为 | 重点断言 |
|---|---|
| [PM 审批和多角色交接](../../dev/tests/test_workflow_handoff_189.py) | 复用旧版 WF 和真实的角色发布、Run 创建、审批、提交。在待批时及一条并行分支完成后各重开数据库一次。两种完成顺序都只创建 4 个 Run，角色新版本不影响进行中的工作流，最终任务进入 in_review。 |
| [双 Cycle 与并行汇合](../../dev/tests/test_loop_replay_189.py) | 两个独立评审在共享工作集发布、绑定后可同时运行。两者都完成且凭据充分才能派发独立验证，后续 Cycle 遵守 blocked_by。最终报告仅启动一次。此样本使用代码与设计评审。 |
| [派发](../../dev/tests/test_workflow.py)及[嵌套 Loop](../../dev/tests/api/test_workflow_multi_nested_loops.py) | 同角色串行、不同角色独立分支可并行。拒绝后按定义返工。嵌套依赖与并行上限按现有规则执行。 |
| [人工决策与投递](../../dev/tests/test_delivery_queue.py) | 已失效唤醒在切换进程前丢弃。人工请求分别在排队、切换和渲染期间到达时，未答复不写进程输入，答复后新投递可继续。 |
| [会话恢复](../../dev/tests/test_runs_lifecycle.py) | 审核、暂停、等待或已改派的步骤不被旧回调重启。审计失败需回滚，调用方已有事务仍可回滚。 |
| [变更和重试](../../dev/tests/test_schedule_changes_189.py) | 变更与业务一起回滚。验证跨连接批准、并发更新、重启、重试时区、角色争用、忙锁后移和漏通知补扫。旧调度和影子对照仍逐项检查。 |
| [调度与收口](../../dev/tests/test_dispatch_plan.py) | 重开数据库后，plan、shadow、legacy 均不重复启动当前步骤，不抢跑依赖。已投影步骤都完成时，还要核对仅存于 workflow_slices 的步骤。 |
| [补证与预检](../../dev/tests/test_context_preflight.py) | 逐条与批量结果对照。证据撤销、候选删除、拆分计划缺失、跨任务引用、Cycle 归属错误和仅旧版投影都进入对应检查。 |
| [停滞恢复](../../dev/tests/test_step_watchdog.py) | 仅有旧 Step、仅有 Slice 和双投影的行为一致。运行中的 Run 不唤醒，孤立步骤仍能恢复，人工等待、角色忙和唤醒上限仍生效。 |
| [等待判定](../../dev/tests/test_wait_facts.py) | 同一次读取中复用工作流和步骤的等待证据。单步决策不阻塞兄弟步骤。人类答复后重新读取，摘要、详情均清除该等待。 |
| [隔离](../../dev/tests/test_v18x_isolation_gate.py)和[随机执行](../../dev/tests/runtime_model/test_random_interleavings.py) | 检查 200 个 Slice 的收件箱和热上下文。随机 DAG 覆盖成功、失败、重开数据库、调度交错与重复回放。 |

## 复跑方式

第一组在两版各执行一次。在仓库根用 git archive f1efa9d0 dev 导出基线，向归档的 dev/tests 仅复制新增的 test_workflow_handoff_189.py，设置 PYTHON 为本机开发虚拟环境的绝对解释器路径。两次分别附加不同的 --junitxml 输出路径，比较 testcase 的 classname、name 和失败、错误、跳过标记。该比较覆盖断言结果，未比较整库、事件流或提示全文。

下面各组有重叠，不累加为总测试数。默认协作组的真实模型测试需单独配置 ANVIL_COLLAB_EVAL_CMD，隔离用例在后面的专组开启。

### v1.88 基线对照

```sh
dev/scripts/test.sh -q --tb=short tests/test_workflow_handoff_189.py tests/test_workflow_snapshot_map.py tests/test_workflow.py \
    tests/test_plan_slices_consumer.py tests/api/test_workflow_multi_nested_loops.py tests/test_collaboration_routing.py \
    tests/test_v18x_working_set.py tests/test_decision_scheduler.py tests/test_v18x_session_slots.py \
    tests/test_workflow_pause_terminate.py tests/test_child_handoff.py tests/api/test_task_mention_multi.py
```

### 运行图与调度

```sh
dev/scripts/test.sh -q --tb=short tests/graph
```

### 变更、迁移和租约

```sh
dev/scripts/test.sh -q --tb=short tests/test_schedule_changes_189.py tests/test_scheduler_module_split.py \
    tests/test_scheduler_phase_timing.py tests/test_scheduler_maintenance.py tests/test_step_lease_renewal.py \
    tests/test_lease_outage_resilience.py tests/test_legacy_compat.py tests/test_canonical_split_plan_paths.py tests/test_step_watchdog.py
dev/scripts/test.sh -q --tb=short tests/test_v18x_migrate.py tests/test_legacy_schema_snapshots.py \
    tests/test_schema_version.py tests/test_db_connection_pool.py tests/test_v18x_execution_backfill.py tests/test_schema_registry.py
```

跨版本[切换探针](schedule_upgrade_probe.py)使用同一个新建临时目录。先将两个提交的 dev 分别导出到临时目录下的 old 和 new，将探针分别复制到各自的 dev/tests/test_schedule_upgrade_probe.py。在两个归档的共同父目录执行以下命令，PYTHON 指向同一虚拟环境的绝对解释器路径。每个阶段都启动新进程。

```sh
set -e
export PROBE_DIR="$(mktemp -d)"
PROBE_STAGE=seed old/dev/scripts/test.sh -q tests/test_schedule_upgrade_probe.py
PROBE_STAGE=upgrade new/dev/scripts/test.sh -q tests/test_schedule_upgrade_probe.py
PROBE_STAGE=rollback old/dev/scripts/test.sh -q tests/test_schedule_upgrade_probe.py
PROBE_STAGE=resume new/dev/scripts/test.sh -q tests/test_schedule_upgrade_probe.py
```

### 补证和看门狗定向复跑

```sh
dev/scripts/test.sh -q --tb=short tests/test_context_preflight.py tests/test_schedule_changes_189.py \
    tests/test_evidence_remediation.py tests/test_evidence_remediation_escalation.py \
    tests/test_context_remediation.py tests/test_v18x_context_packet.py tests/test_context_delivery.py \
    tests/test_legacy_compat.py tests/test_remediation_snapshot.py tests/test_step_watchdog.py \
    tests/test_canonical_split_plan_paths.py tests/test_lease_outage_resilience.py tests/test_step_wake_budget.py
```

### 进程与队列

```sh
dev/scripts/test.sh -q --tb=short tests/test_daemon.py tests/test_daemon_idle_thread.py tests/test_daemon_role_eviction.py \
    tests/test_delivery_queue.py tests/test_run_delivery_queue.py tests/test_run_delivery_retry.py \
    tests/test_run_delivery_perf.py
```

### 恢复与派发

```sh
dev/scripts/test.sh -q --tb=short tests/test_runs_lifecycle.py tests/test_clarify_recovery.py tests/test_recovery_phase1.py \
    tests/test_recovery_phase4.py tests/test_quota_resume_recovery.py tests/test_unified_durable_recovery.py \
    tests/test_step_recovery.py tests/test_step_wake_budget.py tests/test_dispatch_task.py \
    tests/test_dispatch_plan.py tests/test_dispatch_policy.py tests/test_scheduler_transactions.py \
    tests/test_scheduler_bounded_queries.py tests/test_orchestrator_locks.py
```

### 协作、审批与 Loop

```sh
dev/scripts/test.sh -q --tb=short tests/test_workflow.py tests/test_workflow_leases.py tests/test_workflow_lock_critical.py \
    tests/test_workflow_lock_scope.py tests/test_workflow_revision.py tests/test_workflow_pause_terminate.py \
    tests/test_workflow_state.py tests/test_task_concurrency.py tests/test_task_execution_gates.py \
    tests/test_subagent.py tests/test_acceptance_subagent_stream.py tests/test_acceptance_verifier_gate.py \
    tests/test_agent_inbox.py tests/test_child_handoff.py tests/test_collaboration_eval.py \
    tests/test_collaboration_routing.py tests/test_decision_packet.py tests/test_decision_scheduler.py \
    tests/test_loop_carry_summary.py tests/test_loop_expansion_deps.py tests/test_loop_kind_placement.py \
    tests/test_loop_kinds.py tests/test_loop_limits.py tests/test_loop_replay_189.py \
    tests/test_plan_gate.py tests/test_role_boundaries.py tests/test_mention_delivery.py \
    tests/test_v18x_replies.py tests/test_v18x_loop_slices.py tests/test_v18x_loop_slice_edges.py \
    tests/test_v18x_working_set.py tests/test_v18x_session_slots.py tests/test_v18x_isolation_gate.py \
    tests/test_context_delivery.py tests/test_wake_context.py
```

### HTTP API

```sh
dev/scripts/test.sh -q --tb=short tests/api/test_agent_inbox_api.py tests/api/test_decision_enforcement.py tests/api/test_dispatch_decision_api.py \
    tests/api/test_run_release_cas.py tests/api/test_run_reset_guard.py tests/api/test_run_restart_classification.py \
    tests/api/test_run_restart_step.py tests/api/test_runs_api.py tests/api/test_slice_decisions.py \
    tests/api/test_subagent_api.py tests/api/test_subtask_guard.py tests/api/test_subtasks.py \
    tests/api/test_task_children.py tests/api/test_task_execution_gates_api.py tests/api/test_task_mention_multi.py \
    tests/api/test_task_state_machine.py tests/api/test_task_state_review.py tests/api/test_template_meeple_workflow.py \
    tests/api/test_v18x_workflow_contract.py tests/api/test_workflow_api.py tests/api/test_workflow_leases_api.py \
    tests/api/test_workflow_loop_mode.py tests/api/test_workflow_multi_nested_loops.py tests/api/test_workflow_payload_compat.py \
    tests/api/test_workflow_planning_loop.py tests/api/test_workflow_revision_api.py tests/api/test_workflow_slices_api.py \
    tests/api/test_workflow_summary_contract.py tests/api/test_workflow_templates_api.py
```

### 隔离、随机交错与故障注入

```sh
ANVIL_PERF=1 dev/scripts/test.sh -q --tb=short -rs tests/test_v18x_isolation_gate.py tests/runtime_model tests/test_workflow_handoff_189.py \
    tests/test_workflow_snapshot_map.py tests/test_role_snapshot_gc.py tests/test_v18x_visibility.py \
    tests/test_v18x_visibility_packet.py tests/test_v18x_execution_expand.py tests/test_v18x_execution_read_model.py \
    tests/test_v18x_canonical_slice_ssot.py
```

### 规划、上下文与证据

```sh
dev/scripts/test.sh -q --tb=short tests/test_evidence.py tests/test_runtime_split_plan_canonical.py tests/test_plan_slices_producer.py \
    tests/test_evidence_contract_split_plan.py tests/test_slice_evidence_runtime.py tests/test_v18x_split_plan.py \
    tests/test_brief_version_pin.py tests/test_context_fit_shadow.py tests/test_run_status_constants.py \
    tests/test_state_writer_map.py tests/test_human_wait.py tests/test_wait_facts.py \
    tests/test_context_remediation.py tests/test_context_preflight.py tests/test_v18x_context_packet.py \
    tests/test_planning_guards_189.py tests/test_planning_replay_189.py tests/test_brief_session_edit_handoff.py \
    tests/test_context_fit_r1.py tests/test_context_fit_r2.py tests/test_context_fit_r4.py \
    tests/test_prompt_snapshot.py tests/test_status_write_dedup.py
```

### 等待、收口和生命周期锁

此处特意先运行调度测试，再运行审批锁测试。这个顺序能复现旧测试工具泄漏模拟时钟引起的证据过期错误。

```sh
dev/scripts/test.sh -q -rs --tb=short tests/test_wait_catalog.py tests/test_wait_facts.py tests/test_waiting_states.py \
    tests/test_human_wait.py tests/test_invariant_audit.py tests/test_v18x_r_invariants.py \
    tests/test_board_facts.py tests/test_v18x_inbox_expand.py tests/test_task_closeout.py \
    tests/test_workflow_revision.py tests/test_dispatch_plan.py tests/test_workflow_lock_critical.py \
    tests/api/test_awaiting_human_api.py tests/api/test_wait_facts_api.py
```

### 决策权限、退回投递与子代理状态

[使用说明](QUALITY_REVIEWS.md) 包含交付件、报表差异和测试边界三类示例。重点检查跨版本复核失效、提交人变更、过期投递、重启重放、子代理活动与前台占用。运行前端检查时同时覆盖任务详情、切片和工作流图谱。

```sh
dev/scripts/test.sh -q tests/test_quality_reviews.py tests/api/test_quality_reviews_api.py \
    tests/test_finding_delivery.py tests/test_findings_correction.py \
    tests/api/test_workflow_summary_contract.py tests/test_subagent.py
dev/scripts/frontend-check.sh
```
