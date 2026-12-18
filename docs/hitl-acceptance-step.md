# 待人工确认与显式验收步骤（v1.8x HITL）

<!-- DEPRECATED-HISTORICAL -->
> **历史文档（已废弃双路径）**：`accepts_task` 验收步骤/任务级终审双路径已按 #467 决策由独立 verifier 终验与结构化返工闭环取代；本文仅作历史设计记录保留，代码移除由 #481 跟踪。当前行为以 [README](../README.md)、[docs/cli-reference.md](cli-reference.md) 与代码为准。

> 相关 issue：#286–#293。本文记录术语、功能开关、灰度路径与双路径退出条件。
> `GLOSSARY.md` / `docs/adr/` 为本仓库本地文档，不随发布提交；对应建议条目见
> 实现 issue #293 的交付说明。

## 术语

### 待人工确认（awaiting human）

任务读模型上的**派生展示态**，不是持久化状态。条件是：最新 workflow 仍在
running，且存在一个需要自然人处理的等待信号（S1–S8）。API 以加法字段
`awaiting_human` / `awaiting_human_reason` 暴露；任务状态仍为 `in_progress`，
不新增 `tasks.status` 枚举值。

- 与「待任务评审」区分：后者是真实的 `tasks.status='in_review'`，由人类
  通过/驳回整条任务；派生卡片不显示通过/驳回，也不能拖到完成。
- 收件箱、reconcile、任务读模型共用 `services.human_wait` 的同一个 predicate，
  不允许第二套启发式。

### 验收步骤（accepts_task）

工作流 definition JSON 中的可选布尔字段，只允许出现在**终止静态 decision 步骤**：

- `kind=decision`，`decision_authority` 为 `human` 或 `joint`；
- 每个 workflow 最多一个；
- 必须终止（没有下游步骤依赖它）；
- 不能在 loop body 内（loop 阶段/切片只承接本轮验收）。

人类批准该步骤即视为任务验收通过：服务端先执行与任务级最终评审相同的就绪
检查（问题板就绪：completed 或空板无 reviewer 自动放行；未决 gating findings
为空（H6/5B）；无未完成子任务、无其他 running workflow、交付件完整），
就绪则任务直接 `done` 并复用共享完成副作用；不就绪返回 409 且不改状态。
驳回仍走 `on_reject` 返工。`joint` 下 AI 只记录建议。

当 `ACCEPTANCE_STEP_ENABLED` 开启且当前 workflow 只剩该终止 `accepts_task` 步骤
待处理时，允许 reviewer 提前 complete 问题板（`_only_acceptance_step_open`），
以便验收步骤的就绪检查通过；其他 running 步骤仍会阻止 `finding complete`（409）。

`accepts_task` 只存在 definition JSON（ADR-0010），不新增 `workflow_steps` 列；
运行时从定义读取。工作流修订可通过 `patch_steps.fields.accepts_task` 为未来的
终止 decision 步骤补上或撤销，并写回 definition JSON，行为与新建定义一致。

## 功能开关与灰度

`ACCEPTANCE_STEP_ENABLED`（`ANVIL_ACCEPTANCE_STEP`，默认关闭）统一门控：

| 面 | 关闭时 | 开启时 |
|---|---|---|
| 决策批准 | 旧路径：workflow done → `in_review` | 验收步骤批准 → 任务 `done` |
| 任务读模型 | 不返回 acceptance reason，S8 不生效 | S8 返回 `acceptance`（「待最终验收」） |
| Workflow API | 步骤 `accepts_task` 恒为 false/缺省 | 按定义返回 |
| Planner prompt | 不注入验收步骤小节 | 注入 `stages/acceptance-step` |
| 内置审计模板 | 不安装 | 幂等安装并发布 |

灰度以模板/任务为单位：只有定义中声明了 `accepts_task` 的 workflow 走新路径；
未声明的 workflow 完全保持任务级最终评审。关闭开关不会回滚已完成的任务，
已通过验收的任务保持 `done`（有审计）。

## 指标

生产指标（`anvil eval planning metrics --json`）新增：

- `acceptance_step.workflows_with_acceptance_step` / `workflow_share`
- `acceptance_step.tasks_with_acceptance_step` / `task_share`
- `acceptance_step.acceptance_steps_approved`
- `task_level_reviews.total` / `approved` / `rejected`

单 workflow 指标（dossier/metrics service）新增 `acceptance_step.declared`、
`step_ids`、`approved` 与 `task_level_reviews`。

## 双路径退出条件

`task_requires_final_review` 是「任务是否仍需要任务级最终评审」的唯一判决点：
最新 workflow 已批准 `accepts_task` 步骤时为 false，否则为 true；开关关闭时恒为
true。其他状态逻辑不得复制这个分支。

当内置审计/发布模板与 planner 输出都声明验收步骤，且
`acceptance_step.workflow_share` 在一个发布周期内达到目标值、任务级最终评审
次数显著下降时，再评估移除 workflow 任务的最终评审。达到退出条件前，任务级
最终评审始终是验收步骤之外的兜底路径。
