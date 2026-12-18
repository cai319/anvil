<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: dev/backend/anvil/status_vocab.py + dev/backend/anvil/services/readiness.py + dev/backend/anvil/state_writers.py + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_state_machine_docs.py -->

# v1.8x 状态机与就绪模型（定稿）

> 由 `dev/backend/anvil/status_vocab.py`、`anvil/services/readiness.py`、`anvil/state_writers.py` 与 `dev/contracts/api_docs_metadata.json` 生成。请勿手工编辑。

本文件是 v1.8x 执行模型状态机的单一参考：**持久化状态保持精简**；`ready` 与 `Blocked(reason)` 从不落库，由唯一 readiness 纯函数实时派生。
模块边界与依赖见 [ARCHITECTURE.md](ARCHITECTURE.md) / [MODULES.md](MODULES.md)，API 状态转换见 [api-reference.md](api-reference.md)，配置与开关见 [CONFIG.md](CONFIG.md)。

## 1. 核心概念（定稿）

- **Slice 是唯一物理执行单元**：Flat Step 实例化一个无 Cycle 的 Slice；Loop Step 由任务专属 Split Planner 发布 Cycle Split Plan 后，每个 Cycle × Logical Step 实例化一个 Slice（带 `cycle_id` / `logical_step_id` / `loop_item_id`）。
- **Attempt 属于 Slice**：技术重试与原契约内返工创建新 Attempt（`attempt_id = work run id`）；Reply Run 不计 Attempt、不改 Slice 状态；职责/验收边界变化属于重规划，产生新工作实例。
- **Cycle 是物料共享边界**：不是会话边界；同一 Logical Step 跨 Cycle 的 Slice 组成 Lane，较早 Cycle 失败/待重试时本 Lane 后续 Cycle 被 `lane_barrier` 阻塞。
- **首片准入与 Working Set**：每个 Cycle 的首片 Slice 读取 Cycle Entry Materials 并提交 Working Set，由引擎发布；后续 Slice 绑定已发布版本（不自动追随最新）。Cycle 共享的是授权产物集合，不是共享会话。
- **验收证据与返工**：标准/严格流程在人工终审前须经独立 AI verifier 验收；Acceptance Evidence 由引擎记录并绑定不可变 Candidate Version，交付物变化使旧证据失效，实现者不能自判放行。终审驳回反馈路由到受影响 Slice 的会话，返工以新 Attempt 执行（结构化 ReworkPacket 由 #481 跟踪）。
- **单一事实源**：状态列由 `state_writers.json` 声明的唯一模块写入；读模型、调度与 explain 全部消费同一 readiness 结果。

## 2. 持久化状态（最小集合）

| 对象 | 权威列/表 | 持久化状态 | 完成/终态 | 唯一写者 | 边界说明 |
|---|---|---|---|---|---|
| Workflow | `workflows.status` | `running`, `done`, `terminated` | `done`, `terminated` | `anvil.services.workflow_state.transition_workflow` | 草案审批状态保留在 board drafts；workflow 行只持久化 running/done/terminated。 |
| Slice | `workflow_slices.status（同事务投影 workflow_steps.status）` | `pending`, `running`, `submitted`, `approved`, `rejected`, `failed`, `skipped` | `approved`, `skipped` | `anvil.services.workflow_state.transition_step` | Slice 是唯一物理执行单元；rejected 仅为历史打回态读兼容；ready/blocked 不落库。 |
| Cycle | `cycles.state` | `planned`, `published`, `rejected` | — | `anvil.services.cycle_split_plan.publish_split_plan` | Split Plan 发布事务原子创建 published Cycle；planned/rejected 为历史或防御读兼容。 |
| Cycle Split Plan | `cycle_split_plans.state` | `planned`, `validated`, `published`, `rejected` | `published`, `rejected` | `anvil.services.cycle_split_plan.publish_split_plan` | 发布单事务且按 plan hash 幂等；修订计划 supersede 旧计划为 rejected。 |
| Run | `runs.status` | `created`, `projecting`, `running`, `submitted`, `reviewing`, `suspended`, `completed`, `failed`, `abandoned` | `completed`, `failed`, `abandoned` | `anvil.services.runs.set_status` | run_kind=work|reply；Reply Run 无 Attempt、不改 Slice 状态、不参与完成度。 |
| Task | `tasks.status` | `todo`, `in_progress`, `in_review`, `done`, `closed` | `done`, `closed` | `anvil.services.tasks.transition_task` | Task 是人的决策单元；done 为评审通过终态，closed 为人工终止且可 reopen。 |

> `ready`、`blocked`、`blocked_reason` 不是持久化状态，不出现在状态枚举或数据库约束中。

## 3. 派生 readiness（不落库）

唯一实现：`anvil.services.readiness`（`readiness()` / `evaluate()`）。调度计划、读模型、`anvil workflow explain`、`anvil step show`、`anvil slice list/show` 复用同一派生结果，不在调用点重新推导。

- `Ready`：`{"state": "ready", "reason": null}`，表示依赖/闸门满足，可进入调度容量分配。
- `Blocked(reason, object_id, detail, evidence)`：固定枚举如下，`reason` 只能是词表成员。

| Blocked reason | 含义 |
|---|---|
| `dependency` | 上游依赖尚未 approved/skipped（缺失依赖亦归此类）。 |
| `failed_dependency` | 直接或传递依赖处于 failed/rejected。 |
| `lane_barrier` | 同 Lane 前序 Cycle 的 Slice 未完成，或失败后正在恢复/待重试。 |
| `cycle_gate` | Cycle 级 blocked_by 约束的上游 Cycle 尚有未完成 Slice。 |
| `retry_backoff` | next_retry_at 尚未到期（带退避的重试等待）。 |
| `awaiting_human` | 等待 human 权威决策/门禁（Wait Catalog 为单一事实源）。 |
| `role_busy` | 同一角色已有活跃执行；角色容量默认 1。 |
| `runtime_busy` | 运行时/系统容量或熔断占用。 |
| `budget` | 运行/步骤/唤醒预算已耗尽。 |

## 4. 状态转换（v1.8x 执行实体）

以下转换与 [api-reference.md](api-reference.md) 同源，来自 `dev/contracts/api_docs_metadata.json` 并按状态词表校验。

### workflow

Workflow 行状态；草案审批状态保存在 board_drafts。

- Vocabulary: `WORKFLOW_STATUSES`
- States: `running`, `done`, `terminated`

| From | To | Trigger |
|---|---|---|
| `running` | `done` | all slices approved/skipped and no pending waits |
| `running` | `terminated` | human terminate / cancel |

### workflow_step

Step/Slice 持久化状态（canonical 为 workflow_slices.status，workflow_steps 是同事务兼容投影）；ready/Blocked(reason) 由 readiness 纯函数派生，不落库。

- Vocabulary: `WORKFLOW_STEP_STATUSES`
- States: `pending`, `running`, `submitted`, `approved`, `rejected`, `failed`, `skipped`

| From | To | Trigger |
|---|---|---|
| `pending` | `running` | scheduler dispatch |
| `running` | `submitted` | agent submit |
| `submitted` | `approved` | review approve |
| `submitted` | `rejected` | review reject (legacy read compatibility) |
| `submitted` | `failed` | verification failed |
| `running` | `failed` | technical/semantic failure |
| `pending` | `skipped` | human skip / cancelled downstream |
| `failed` | `pending` | recovery retry / rework |

### cycle

Cycle 持久化状态；Split Plan 发布事务原子创建 published Cycle 与 Slices，planned/rejected 仅历史或防御读兼容；可执行性由 readiness 派生，不落库。

- Vocabulary: `CYCLE_STATUSES`
- States: `planned`, `published`, `rejected`

| From | To | Trigger |
|---|---|---|
| `planned` | `published` | Split Plan publish (atomic with Cycles + Slices) |
| `planned` | `rejected` | Split Plan rejected or superseded before publish |

### cycle_split_plan

Cycle Split Plan 生命周期（planned -> validated -> published/rejected）；发布为单事务且按 plan hash 幂等。

- Vocabulary: `SPLIT_PLAN_STATUSES`
- States: `planned`, `validated`, `published`, `rejected`

| From | To | Trigger |
|---|---|---|
| `planned` | `validated` | exact Loop Body coverage and constraints validated |
| `validated` | `published` | publish transaction commits Cycles + Materials + Slices |
| `planned` | `rejected` | validation rejected or superseded before publish |
| `validated` | `rejected` | publish conflict or superseded by revised plan |
| `published` | `rejected` | superseded by revised plan for the same Loop |

### run

Run 执行状态；suspended 表示等待下一条消息而非失败。

- Vocabulary: `RUN_STATUSES`
- States: `created`, `projecting`, `running`, `submitted`, `reviewing`, `suspended`, `completed`, `failed`, `abandoned`

| From | To | Trigger |
|---|---|---|
| `created` | `projecting` | delivery starts |
| `projecting` | `running` | runtime process started |
| `running` | `suspended` | turn ended / waiting for input |
| `suspended` | `running` | next delivery / wake |
| `running` | `submitted` | agent submits |
| `submitted` | `reviewing` | review starts |
| `running` | `completed` | successful completion |
| `running` | `failed` | terminal failure |
| `suspended` | `failed` | watchdog timeout / failure |
| `created` | `abandoned` | ttl cleanup / stale run |
| `suspended` | `abandoned` | idle ttl cleanup |

### task

任务生命周期（审批与执行门禁由服务层校验）。

- Vocabulary: `TASK_STATUSES`
- States: `todo`, `in_progress`, `in_review`, `done`, `closed`

| From | To | Trigger |
|---|---|---|
| `todo` | `in_progress` | claim / workflow step starts / planning starts |
| `in_progress` | `in_review` | submit (workflow steps complete) |
| `in_review` | `done` | final review approve / acceptance |
| `in_review` | `in_progress` | final review reject (rework) |
| `todo` | `closed` | cancel / manual close |
| `in_progress` | `closed` | cancel / manual close |
| `in_review` | `closed` | cancel / manual close |
| `closed` | `todo` | reopen |

## 5. 不变量与校验

- `ready` / `blocked` / `blocked_reason` 仅派生，不得持久化或作为状态枚举值。
- `approved` / `skipped` 为 Slice 完成终态；Workflow 仅在全部 Slice 为完成终态且无未决等待时为 `done`/`terminated`。
- 同一 Slice 同时最多一个活跃 work run/lease；旧 lease/fence/attempt 迟到提交被拒。
- 同一角色容量默认 1；独立 Lane/Cycle 在依赖、`blocked_by` 与容量允许时可并行。
- 状态列单写者清单：`dev/contracts/state_writers.json`；生成物漂移由 `scripts/check_drift.py`（docs 类别）阻断。

## Generated build checks

```bash
cd dev
.venv/bin/python scripts/gen_state_machine_docs.py --check
.venv/bin/python scripts/check_docs_drift.py
```
