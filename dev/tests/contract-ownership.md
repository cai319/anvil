# service ↔ API 测试所有权（v1.71 #194）

本文件是测试治理的契约：每一对 service 测试与 API 测试，先声明**哪一层拥有契约**，
另一层只保留对外可见行为的 smoke。新增/修改测试时按本表放置断言，避免同一领域规则
在两个层次各写一遍。

## 所有权规则

| 层次 | 拥有 | 不拥有 |
|---|---|---|
| **Service**（`tests/test_*.py`） | 持久化状态、领域不变量、CAS/幂等、生命周期、计算/校验细节 | HTTP 状态码、鉴权、JSON 字段名/序列化形状 |
| **API**（`tests/api/test_*.py`） | HTTP 状态码（201/204/4xx）、鉴权/权限、请求校验、响应字段与序列化契约 | 数据库列值、领域状态机的内部细节、算法结果（指纹/commit/CAS 等） |
| **Cross-layer smoke** | 允许 API 测试对关键副作用做**一笔**最小观察（如"新步骤已落库"），但不得复制 service 层的完整断言集 | — |

判断口径：如果一条断言的期望值完全由 service 规则决定、且 service 测试已经覆盖，
它属于 service 层；API 层只应断言"该结果通过 HTTP 被正确暴露"。

## 所有权表

| 领域 | Service 测试（拥有领域/持久化） | API 测试（拥有 HTTP/序列化） | 跨层 smoke |
|---|---|---|---|
| 任务状态机 / 单写者 | `test_task_transition.py` | `api/test_task_state_machine.py`、`api/test_tasks.py` | API 保留 4xx/409 与响应 `status` token；CAS 明细只在 service |
| 工作流 / 步骤 / 审批 | `test_workflow.py`、`test_workflow_revision.py`、`test_workflow_state.py` | `api/test_workflow_api.py`、`api/test_workflow_revision_api.py`、`api/test_workflow_slices_api.py` | API 保留状态码与响应形状；revision 的 kind/依赖重连只在 service |
| 任务就绪 | `test_task_readiness.py`、`test_findings_readiness.py`、`test_rework_packet.py` | `api/test_task_state_review.py` | API 保留 409/200；blocker code/message/order 只在 service |
| 运行 / 生命周期 | `test_runs_lifecycle.py`、`graph/test_state_cas.py` | `api/test_runs_api.py`、`api/test_run_restart_*.py` | API 保留 `cycle_key` 响应契约；`slice_key` 列不写入只在 service |
| 角色 / inbox | `test_agent_inbox.py`、`test_role_effort.py`、`test_role_eval.py` | `api/test_agent_inbox_api.py`、`api/test_inbox.py`、`api/test_role_effort_api.py` | API 保留 cursor/未读数与 403；cursor 行只写 `cycle_key` 只在 service |
| 派遣 / 委派 | `test_dispatch_task.py`、`test_delegation_starvation.py`、`test_workflow.py`（步骤阻塞） | `api/test_dispatch_api.py`、`api/test_delegation.py`、`api/test_delegation_request.py` | API 保留 201/409/403 与 dispatch 响应；行级持久化只在 service |
| 问题板 / findings | `test_review_packets.py`、`test_workflow.py`（board gate） | `api/test_issue_board_api.py`、`api/test_review_packet_api.py` | API 保留板/发现项响应与权限；级联删除等持久化由 service 拥有 |
| 知识 | `test_knowledge.py`、`test_knowledge_search.py`、`test_wake_context.py` | `api/test_knowledge_library.py`、`api/test_task_knowledge.py`、`api/test_knowledge_quality_api.py` | API 保留分页/过滤/字段形状；hit_count 落库只在 service |
| 沙箱 / 检查作业 | `test_sandbox_jobs_service.py`、`test_sandbox_check_jobs_service.py`、`test_sandbox_worker.py` | `api/test_poc_jobs_api.py`、`api/test_check_jobs_api.py`、`api/test_poc_jobs_m2b.py` | API 保留 201/400/403/409 与状态 token；kind/tier/finding 领域规则只在 service |
| 产物门禁（artifact gate） | `test_artifact_gate.py` | `api/test_artifact_gate_api.py` | API 保留 409/200 与 `artifact_verification.ok`；指纹/commit/文件列表只在 service |
| 任务澄清 | `test_clarification.py` | `api/test_clarification_api.py` | API 保留澄清响应字段与 422；round/weight/CAS 明细只在 service |
| Subagent 只读 | `test_subagent.py` | `api/test_subagent_api.py` | API 拥有字段映射与 403；状态落库只在 service |
| cycle_key 兼容 | `test_slice_cycle_rename_compat.py`、`test_migrations_*` | `api/test_cycle_key_prefer_api.py`、`api/test_legacy_cycle_input_rejected.py` | API 保留"只暴露 cycle_key / legacy 输入 422"；回填与双写停写只在 service |
| 对账 | `test_reconcile.py` | `api/test_reconcile_api.py` | API 保留只读报告与 repair 权限；漂移检测算法只在 service |
| 任务删除清理 | `test_task_delete_cleanup.py` | `api/test_issue_board_api.py::test_board_cleanup_and_assign_guard` | 问题板/评审人级联删除目前只在 API 集成流覆盖，保留为跨层 smoke |
| 后台作业 / 异步任务删除（#453/#457） | `test_background_jobs.py`、`test_task_delete_cleanup.py`（DB 状态迁移、清理计划、文件删除、重试） | `api/test_background_jobs_api.py`、`api/test_task_delete_background.py`（HTTP 202/204、`X-Anvil-Job-Id`、job 状态/重试、404 不可见） | API 只保留一条跨层 smoke（清理阻塞期间 workspace 仍存在）；`tasks`/`task_workspaces` 持久化与文件删除断言只在 service |
| 投递队列重试 / 快照物化（#444/#445/#457） | `test_run_delivery_queue.py`、`test_run_delivery_retry.py`、`test_run_home_materialization.py` | — | 队列重试/退避/指标、stalled reaper 不提前提升排队 run、run home 额外文件检测都在 service/graph seam |
| 历史保留 / 调度清理（#452/#457） | `test_history_retention.py`、`test_rollback_flags.py`、`test_scheduler_maintenance.py` | — | 持久化清理范围、ADR-0020 豁免、回滚开关都在 service/phase seam |
| 经验整合 shadow 去重（#451/#457） | `test_lesson_consolidation_shadow_dedupe.py`、`test_lesson_consolidation_apply.py` | — | 指纹含候选 + 比较池内容/状态；ADR-0020 append-only/回滚由 service 拥有 |
| v1.88 架构收口（#467–#494） | `test_canonical_split_plan_paths.py`（Split Plan canonical Slice 恢复/租约/wait/证据/收尾）、`test_dispatch_plan.py`、`test_acceptance_verifier_gate.py`、`test_rework_packet.py`、`test_wait_catalog.py`、`test_unified_durable_recovery.py`、`test_task_closeout.py`、`test_v18x_canonical_slice_ssot.py`、`test_v18x_split_plan.py`、`test_rollback_flags.py`、`test_work_queue.py`、`test_v18x_evidence_release.py`、`test_legacy_context_boundary.py` | `api/test_dispatch_plan_api.py`、`api/test_v18x_split_plan_api.py`、`api/test_acceptance_verifier_api.py`、`api/test_permission_matrix.py` | API 只保留状态码/响应契约与权限矩阵；Split Plan 调度读取、恢复/租约凭证、wait 推导、证据规则与收尾归属由 service 测试拥有 |

## #194 退役记录（非拥有层）

只删除非拥有层中与 service 测试重复的断言，保留端点调用与对外可见断言，
因此生产代码执行路径不变、覆盖率不下降。

| 文件 | 退役的重复断言 | 拥有该断言的 service 测试 |
|---|---|---|
| `api/test_runs_api.py::test_start_run_accepts_cycle_key_and_returns_cycle_only` | 直读 `runs.slice_key/cycle_key` 列的持久化断言 | `test_runs_lifecycle.py::test_create_run_writes_cycle_only` |
| `api/test_agent_inbox_api.py::test_me_inbox_commit_cycle_key_writes_cycle_only_cursor` | 直读 `role_inbox_cursors` 行的 cursor 持久化断言 | `test_agent_inbox.py::test_commit_cycle_key_writes_cycle_only_cursor` |
| `api/test_check_jobs_api.py::test_human_create_check_without_finding` | `kind`/`finding_id`/`tier` 领域不变量断言 | `test_sandbox_check_jobs_service.py` |
| `api/test_artifact_gate_api.py::test_artifact_gate_api_blocks_approval_until_branch_matches` | 文件路径、commit、actual_sha256 校验明细 | `test_artifact_gate.py` |
| `api/test_workflow_revision_api.py::test_external_node_revision_api_roundtrip` | external step 的 `kind` 与依赖重连断言 | `test_workflow_revision.py` |

未退役的跨层断言（保留）：问题板删任务的级联清理、派遣 mention 触发的 dispatch 行、
restart 重置 context-return 字段——这些副作用没有对应的 service 层断言，保留为
跨层 smoke；后续若 service 层补上，再按本表退役 API 侧的重复部分。

## 覆盖率快照（去重前后）

使用仓库现有工具（`dev/scripts/benchmarks/coverage_snapshot.py`，source=`anvil,anvil_cli`）：

```bash
cd dev
python -m scripts.benchmarks.coverage_snapshot --targets tests \
    --output /tmp/194-coverage-before.json --data-file /tmp/194-before.coverage
python -m scripts.benchmarks.coverage_snapshot --targets tests \
    --output /tmp/194-coverage-after.json --data-file /tmp/194-after.coverage \
    --baseline /tmp/194-coverage-before.json --compare
```

| 快照 | 总覆盖率 | statements | missing |
|---|---:|---:|---:|
| 去重前（本分支基线） | 81.69% | 44554 | 8158 |
| 去重后 | 81.69% | 44554 | 8158 |

`compare_snapshots` 结果：`ok=true, overall_delta=0.0, regressions=[]`。
全量后端：**2447 passed / 77 skipped**（前后两次完整运行一致）。
断言删除不改变生产代码执行路径，覆盖率不下降。

## 权限矩阵（v1.71 #195）

权限契约的唯一新增入口是 `api/test_permission_matrix.py`：一张
`role × task/step state × endpoint/action -> expected status` 的参数化表
（当前 168 行 + 1 个表结构自检；#457 新增 system metrics / jobs / task page / workflow summary 分组；v1.88 新增 frontend metrics / invariants 权限行）。
每一行是一个独立 `case_id`，端点调用与鉴权 fixture 与原测试一致：

- `role` ∈ `human | agent | system`；`agent` 使用真实 `sessions` 行
  （不是 `ANVIL_TEST_AUTH` 旁路），`system` 使用保留伪角色 `system`。
- `state` 取任务状态（`todo/in_review/done/closed`）、步骤状态
  （`submitted/running`）或范围状态（`participant/non_participant/bound`）。
- 期望值只来自公开 HTTP 状态（403/409/2xx），不触碰内部实现。

新增权限规则时先加一行到 `CASES`，再补一个 `setup(...)` 资源工厂；不要把
同一条规则复制成独立的测试函数。原有场景测试保留为回归 smoke，矩阵行号即
下方映射；因此不会因为“并入表”而丢失任何 403/409 场景。

### 原测试 -> 矩阵行映射

| 原测试（`tests/api/`） | 矩阵 `case_id` |
|---|---|
| `test_security_human_only.py::test_agent_cannot_review_task` | `security_human_only.review_task_{agent,system,human}` |
| `::test_agent_cannot_review_workflow_gate` | `security_human_only.review_step_{agent,system,human}` |
| `::test_agent_cannot_delete_or_patch_task` | `security_human_only.{patch,delete}_task_{agent,human}` |
| `::test_agent_cannot_approve_drafts_or_budget` | `security_human_only.approve_draft_{agent,human}`、`budget.put_{agent,human}` |
| `test_task_state_machine.py::test_done_is_final` | `task_state.done_{cancel,reopen,unclaim,patch}_human` |
| `::test_closed_only_reopens_to_todo` | `task_state.closed_{cancel,patch,unclaim,reopen}_human` |
| `test_security_hardening.py::test_runtime_registration_is_human_only` | `security_hardening.runtime_register_{agent,human}` |
| `::test_role_token_cannot_touch_unrelated_bound_task` | `security_hardening.comment_{bound_none,participant}_agent` |
| `::test_agent_task_list_and_read_are_scoped` | `conformance.task_read_{participant,non_participant}` |
| `::test_agent_cannot_read_other_tasks_board_drafts` | `security_hardening.board_draft_non_participant` |
| `::test_read_endpoint_authorization_matrix` | `security_hardening.{workspace_read,run_read,task_knowledge_repos,inbox_bound}_*`、`templates.list_*` |
| `::test_board_draft_created_by_comes_from_principal` | `board_draft.create_{cross_task,participant}` |
| `::test_run_token_cannot_read_another_task_inbox` | `security_hardening.inbox_bound_{other,own}_task` |
| `::test_mcp_env_never_returned_and_reads_are_human_only` | `mcp.{list,create}_{agent,human}` |
| `::test_runtime_definition_and_events_are_human_only` | `security_hardening.runtime_definition_read_{agent,human}` |
| `test_conformance_fixes.py` 提醒/run/派发/读取/审计段 | `reminders.*`、`runs.create_agent`、`conformance.{dispatch,plan}_agent`、`conformance.{timeline,diff,workspace_tree,run_read}_*`、`audit.list_{agent,human}` |
| `test_runtimes.py::test_default_runtime_set_requires_human` | `runtimes.default_set_{agent,human}` |
| `test_runtime_definition.py::test_definition_put_requires_human` | `runtime_definition.put_agent` |
| `test_sandbox_api.py` 权限段 | `sandbox.{status,self_check}_{agent,human}` |
| `test_reconcile_api.py` 权限段 | `reconcile.{read,repair}_{agent,human}` |
| `test_tokens_reset_api.py::test_token_counter_reset_is_two_scope` | `tokens.reset_{agent,human}` |
| `test_role_session_reset.py::test_role_session_reset_requires_human` | `role_session_reset.agent` |
| `test_role_runtime.py::test_update_role_runtime_requires_human` | `role_runtime.put_agent` |
| `test_role_avatar.py::test_avatar_update_requires_human` | `avatar.put_agent` |
| `test_knowledge_library.py` 三个 human-only 用例 | `knowledge.{cards,task_cards,stats}_{agent,human}` |
| `test_task_knowledge.py` 权限段 | `task_knowledge.{read,write}_*` |
| `test_issue_board_enable.py::test_enable_rejects_archived_task_and_non_human` | `issue_board.enable_agent` |
| `test_issue_board_api.py` 权限段 | `findings.create_{non_reviewer,human,reviewer}`、`issue_board.agent_create_board_task`、`reviewers.assign_{agent,human}` |
| `test_workflow_template_delete.py::test_delete_requires_human_and_status_filters` | `templates.delete_{agent,human}` |
| `test_workflow_templates_api.py::test_template_mutations_require_human` | `workflow_templates.create_agent` |
| `test_subagent_api.py::test_subagent_read_endpoints` | `subagent.read_other_role` |
| `test_check_jobs_api.py::test_agent_check_requires_bound_task` | `check_jobs.create_{unbound,bound}_agent` |
| `test_poc_jobs_api.py` / `test_poc_jobs_m2b.py` 权限段 | `poc_jobs.{create,list,approve,reject}_*` |
| `test_context_note.py::test_context_note_permission_and_future_prompt` | `context_note.non_participant` |
| `test_task_deliverables_explicit_api.py` 权限段 | `deliverables.write_{participant,non_participant,human}` |
| `test_memory.py::test_knowledge_search_validation_and_task_permission` | `memory.search_cross_task_agent` |
| `test_lesson_detail.py::test_harvesting_role_can_fill_lesson_fields` | `lesson.fill_non_owner` |
| `test_subtask_guard.py` 权限段 | `subtask_guard.{top_level,foreign_parent,own_parent,override_repo,override_branch}_*` |
| `test_workspace_knowledge.py` 权限段 | `workspace_knowledge.{create_non_member,harvest_non_member,approve_agent}` |
| `test_action_cards.py::test_agent_prepares_human_executes` | `action_card.approve_{agent,human}` |
| `test_work_items_api.py::test_work_items_requires_human` | `work_items.list_{agent,human}` |
| `test_role_expand.py` 权限段 | `role_expand.{agent_without_approval,human_forbidden}` |
| `test_role_suggestion_api.py::test_non_planner_cannot_bind_roster` | `role_suggestion.assign_existing_non_planner` |
| `test_delegation.py` 403 段 | `delegation.{wrong_parent_step_role,parent_step_role_human,owner_cannot_accept}` |
| `test_delegation_observability.py::test_metrics_expose_delegation_observability` | `delegation.wrong_parent_step_role`（同一父步骤角色规则） |
| `test_knowledge_harvest_reminders.py::test_cindy_can_propose_task_knowledge_only` | `knowledge.forced_status_agent` |
| `test_m4_completion.py::test_run_session_token_binds_role_and_task` | `m4_completion.claim_bound_other` |
| `test_system_metrics_api.py::test_system_metrics_is_human_only` | `system_metrics.{agent,system,human}` |
| `test_system_metrics_api.py` / `test_system_invariants_api.py`（#468/#491） | `frontend_metrics.{agent,human}`、`system_invariants.{agent,human}` |
| `test_background_jobs_api.py` 权限段 + `test_task_delete_background.py` 重试 owner | `jobs.submit_agent`、`jobs.submit_human_idempotent`、`jobs.get_{owner_agent,other_agent,system,human}`、`jobs.retry_{owner_agent,other_agent,human}`、`jobs.list_{owner_agent,human}` |
| `test_task_list_page.py::test_task_list_page_filters_for_agent_participants` | `task_page.{participant_agent,non_participant_agent,human}` |
| `test_workflow_summary_contract.py` + `test_permission_matrix.py::test_v187_review_permission_cases_are_present` | `workflow_summary.{task_participant_agent,task_non_participant_agent,workflow_participant_agent,workflow_non_participant_agent,human}` |

### 保留在域测试、不并入矩阵的 403 / 409

这些不是“角色 × 状态”的通用鉴权规则，或需要断言错误正文/工具配置，继续由
所属域测试拥有，避免矩阵丢掉它们的外部可见契约：

- 认证机制：`test_security_hardening.py` 的共享 token 冒充、events query-token；
  `test_request_auth_dedupe.py` 的旁路复用。
- 域契约：`test_artifact_sync_template.py`（委派指引正文）、
  `test_issue_board_export.py`（外部工具权限）。
- 非鉴权 409：workflow revision / 乐观锁版本冲突 / 模板校验 / artifact 指纹 /
  配额上限等，留在各自域测试；矩阵只覆盖任务与步骤状态导致的 409。

### 覆盖率快照（#195 前后）

```bash
cd dev
python -m scripts.benchmarks.coverage_snapshot --targets tests \
    --output /tmp/195-coverage-before.json --data-file /tmp/195-before.coverage
python -m scripts.benchmarks.coverage_snapshot --targets tests \
    --output /tmp/195-coverage-after.json --data-file /tmp/195-after.coverage \
    --baseline /tmp/195-coverage-before.json --compare
```

| 快照 | 总覆盖率 | statements | missing |
|---|---:|---:|---:|
| 矩阵加入前（本分支基线） | 81.69% | 44554 | 8158 |
| 矩阵加入后 | 81.70% | 44554 | 8154 |

`compare_snapshots` 结果：`ok=true, overall_delta=+0.01, regressions=[]`。
全量测试：**2587 passed / 77 skipped**。一次 coverage 运行中
`tests/test_daemon.py::test_context_rotation_saves_knowledge_snapshot`
在并发负载下偶发失败，单独重跑与整套重跑均通过（与本票无关的 daemon 计时用例）。
API 子集 **908 passed**。
