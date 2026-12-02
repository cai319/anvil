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
