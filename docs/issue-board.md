# 问题板（Issue Board）

> 作者 / 维护者：ikaruga 00818083

问题板是任务级可选能力：**创建任务时**选择启用（Web 新建任务表单默认勾选，可显式取消；
前端创建请求始终显式传 `issue_board_enabled: true|false`）。启用后任务详情增加「问题板」
页签，集中收集本任务排查出的**安全问题**。审查者在 agent 会话中通过 CLI 按固定字段
填写 finding；问题板与 findings 在页签内完整展示，人类在最终评审阶段确认/处置 findings
并完成最终评审。

v1.87.7 起：

- **问题板只在创建任务时启用**。任务创建后的动态「后启用问题板」入口（前端按钮/面板、
  `POST /tasks/{id}/issue-board/enable` API、后端服务逻辑）已移除；`PATCH /tasks/{id}`
  尝试把 `issue_board_enabled` 改为 `true` 返回 409。历史已启用问题板的任务继续正常
  运行、可读可写。
- 创建时启用问题板保持 `plan_first` 规划语义：由 planner/Cindy 按现有角色选择审查者；
  不再存在运行中后启用改写 `plan_first` 的路径。
- 未启用问题板的任务行为不变（不创建问题板页签，也不要求 finding 结单）。

## 1. 角色与权限

| 动作 | 谁可以 | 入口 |
|---|---|---|
| 启用问题板 | 人类（仅创建任务时） | Web 新建任务、`anvil task create --issue-board`、`POST /tasks`（`issue_board_enabled`） |
| 指定 reviewer | planner/Cindy、onboarding 助理、human | `POST /tasks/{id}/reviewers`、`anvil task reviewers` |
| 创建/编辑/提交 finding | `task_reviewers`（Agent，含其 run token） | `anvil finding add/update/submit` |
| 标记问题板完成 | `task_reviewers`；**无绑定 reviewer 且全部 finding 已决时人类可安全结单** | `anvil finding complete --summary`、`POST /tasks/{id}/findings/complete` |
| 确认/误报/要求重评/重新打开 | 仅人类（`require_human`） | Web 问题板抽屉、API |
| 最终任务通过 | 人类，且问题板**就绪** + 未决 gating findings 为空 + 交付件完整 | Web 评审横幅、`POST /tasks/{id}/review` |

- Web 页面**不代写** finding：填写是审查者的职责，页面只做展示与人工决策。
- Agent 创建子任务时不能启用问题板。
- reviewer 必须是已存在、启用、非 onboarding 角色，且**每个** reviewer 都出现在当前
  running workflow 的角色集合中；否则 workflow 草案创建/批准会被 409 拒绝。新增 reviewer
  时若已有 running workflow 且该角色未被覆盖，同样 409。
- reviewer 落库后按阶段唤醒：结果评审（`in_review`/`done`）立即派 `[anvil:findings]`
  run；workflow 运行中若 reviewer 还有未完成步骤，则交给该步骤处理（步骤协议注入
  finding 写入），步骤已过或没有对应步骤时立即唤醒；`todo` 规划期不触发。workflow
  完成但问题板未完成、或人工退回/重开问题板时仍会自动唤醒 reviewer。
- **人工安全结单**（v1.87.7）：问题板已启用、未 `completed`、**未绑定任何 reviewer**、
  且不存在 `draft / submitted / changes_requested` finding 时，human 可通过问题板页面
  「人工完成问题板」或 `POST /tasks/{id}/findings/complete` 结单；`summary` 必填，
  服务写入 `finding_board.complete` 审计（`by_human`、`reviewers`）与 comment，并触发
  后续评审收敛。reviewer 已绑定时 human 不能绕过（403）；非 reviewer agent 仍 403；
  service 权限为权威（API 不重复 gate）。
- v1.51 起，pending `role_suggestion` 会阻止 workflow / workflow_revision 审批；
  `authorize` 建议批准后由 planner 创建/绑定角色，完成前审批保持锁定。

## 2. Finding 字段

提交时全部必填；草稿可以只填部分。

| key | 中文 | 约束 |
|---|---|---|
| `title` | 问题标题 | ≤200 |
| `risk_type` | 风险类型 | injection / authn_authz / info_disclosure / ssrf / path_traversal / deserialization / race_condition / memory_safety / logic_flaw / crypto / supply_chain / dos / config / other |
| `severity` | 严重等级 | critical / high / medium / low / info |
| `module` | 问题所在模块 | ≤500 |
| `function_name` | 问题函数 | ≤500 |
| `file_path` | 文件 | ≤1000 |
| `line_numbers` | 行号 | 字符串，如 `123` / `123-145` |
| `preconditions` | 触发前置条件 | 长文本 |
| `reasoning_chain` | 推理链（CoT） | 长文本 |
| `risk_description` | 问题风险描述 | 长文本 |
| `attack_path` | 攻击路径（数据流分析） | 入口 / source / 传播 / sink 点 |
| `trigger_point` | 触发点 | 长文本 |
| `poc_status` | PoC 状态 | provided / not_verified / not_applicable |
| `poc` | 技术证明 / 豁免原因 | provided 时填 PoC；否则填豁免原因；均必填 |
| `fix_priority` | 修复优先级 | P0 / P1 / P2 / P3 |
| `fix_suggestion` | 修复建议 | 长文本 |
| `confidence` | 问题最终置信度 | 0–100 整数 |

后端字段/枚举的单一来源是 `services/findings.py` 的 `FIELD_SPECS`，API 与前端通过
`GET /tasks/{id}/findings/schema` 读取；CLI `anvil finding template` 提供同一份字段清单
和枚举，提交时仍由后端权威校验。

### 2.1 受控 PoC 与「已验证」

- `poc_status` 仍是**手工字段**（provided / not_verified / not_applicable），后端不自动
  改写。
- finding 额外返回派生字段 `verification`：`verified | pending | failed | blocked | none`，
  由绑定该 finding 的 `sandbox_jobs` 推导（任一 succeeded → verified；运行中 → pending；
  全部结束无成功 → failed）。没有作业时为 `none`。
- finding 抽屉可新建 PoC 作业并查看日志/证据/产物；safe 作业自动执行，relaxed 需 human
  在收件箱批准。成功作业在问题板显示「已验证」chip，供 reviewer 判断是否确认。

## 3. 状态机与收口语义

Finding：

```
draft ──submit──▶ submitted ──┬─ confirm ────────▶ confirmed（锁定）
  ▲                           ├─ false-positive ─▶ false_positive（锁定）
  │                           └─ request-changes ─▶ changes_requested
  └────────── update ◀──────────────┘（补证后重新 submit）

submitted ──withdraw（作者在 human 处置前撤回）──▶ withdrawn（终态，不计入门禁）
```

- `draft` / `changes_requested` 可编辑、可删除；`submitted` 等待 human 处置或作者撤回；
  已决策状态锁定。
- human 可对 confirmed / false_positive 执行 reopen，回到 `changes_requested`，留审计。
- `withdrawn` 不参与空板/待处理/门禁/最终汇总计数。

问题板：

```
in_progress ──reviewer complete（workflow 已结束 + 无 draft/changes_requested + summary）──▶ completed
      │                 或 human 安全结单（无 reviewer + 全部 finding 已决 + summary）
      ▲                                                                                        │
      └────────── human request-changes / reopen board / 后续 finding 写入自动重开 ◀──────────┘
```

- **空问题板自动放行（v1.87.7）**：启用问题板、0 条有效 finding（排除 withdrawn）、
  无 `draft/changes_requested/submitted` 待处理、且**没有绑定 reviewer** 时，
  `enter_review` / `final_review` / `acceptance` 就绪检查与 closeout 自动放行；不要求
  reviewer 显式 `finding complete --summary`，不生成问题板确认卡。
- **有 reviewer 绑定**：问题板未结单时继续等待 reviewer 完成并提交最终 `summary`，
  不自动跳过。
- **无 reviewer 的非空问题板**：全部 finding 已决后由 human 安全结单（见 §1）；否则
  继续显示待处理/待确认状态。
- **H6/5B 最终评审 findings 口径**：所有非 withdrawn finding 都在最终汇总/问题板视图中
  呈现给 human；只有未决 **gating** findings 阻断最终评审（critical/high 总是 gating；
  medium 仅核心关联/critical 风险时 gating；low/info 不阻断，可在最终阶段批量确认/
  已阅）。摘要接口暴露 `all_total`、`gating_pending`、`pending_gating`、
  `gating_pending_by_status/ids`、`empty`、`has_reviewers`、`auto_passed`、
  `human_can_complete`、`review_ready`、`final_summary` 等字段（additive）。
- 任务闸门：

  - `enter_review`：任务 `in_progress/todo`、无未完成子任务、问题板**就绪**（completed
    或空板无 reviewer 自动放行）、最新 workflow 已 done；**不要求 findings 全部已决**。
  - `final_review` / 最终通过：无其他 running workflow、无未完成子任务、问题板就绪、
    未决 gating findings 为空、交付件完整；`POST /tasks/{id}/review {approve:true}`
    才允许通过。
  - 澄清未确认（`in_progress|stale`）时不能创建 workflow / workflow_revision 草案，
    也不能直接 claim / submit；pending `role_suggestion` 会阻止 workflow 审批。
  - **workflow 仍在 running 时不得 complete 问题板**（返回 409）。多切片/多步骤任务必须
    等所有切片执行完，`_finalize_if_done` 将 workflow 置为 done 并创建
    `[anvil:findings]` run 后，reviewer 再收口；这样后续切片不会因为问题板提前完成而
    写不进 finding。
  - v1.88.0（#481）移除了 `accepts_task` 验收捷径：任何 workflow 仍在 running 时
    complete 问题板都返回 409，任务统一经独立 verifier 验收 + human 最终评审收口。
  - 历史或异常数据中问题板已提前 completed、但任务仍在 `todo/in_progress` 时，
    后续切片写入 finding 会自动把问题板重开（`finding_board.auto_reopen` 审计），
    不阻断 workflow。
  - **死路评审卡消除**：任务 `in_review` 但问题板/finding 未就绪（reviewer 未完成、
    gating findings 未决、changes_requested 返工中）时，不生成 `task_review` 收件箱卡；
    空板自动放行或问题板就绪（或等待唯一汇总卡）后才生成对应可执行卡。409 文案必须
    可执行（指向问题板待确认项、人工结单或等待 reviewer 状态）。

### 3.1 终审驳回后的反馈路由

终审驳回（`POST /tasks/{id}/review {approve:false}`）**不重置 workflow 步骤**、不重新
澄清、不新建主任务，也不走 `task submit` 重交：

- 系统默认把反馈路由到最新 workflow **最后一个可执行物理切片/步骤会话**；human 也可
  显式指定物理 `target_slice_id` / `target_step_id`（不一致、不属于最新 workflow、
  指向 loop header 或多个 cycle 的歧义逻辑 id 返回 409 fail closed）。
- 路由通过切片级 reply run 继承该物理切片上下文，并在时间线记录物理切片坐标 mention；
  审计写 `review.feedback_routed`。
- 目标切片角色按最短可行路径处理：**补充**（`@` 对应可映射物理 step/slice 会话）、
  **返工**（从最终交付物定位覆盖它的最短物理切片路径；loop 需定位具体 cycle 的物理
  slice，只重做必要执行单元）、**无法映射到现有 step** 时 `task dispatch`/委派子任务；
  完成后回流并重新汇总交付件/问题回到最终评审。**workflow 定义与结构保持不变。**
- 无 workflow 或 workflow 无物理切片时回退到既有 assignee 返工通知；直接任务无
  workflow 时驳回仍回到 `in_progress`。反馈路由活跃期间，非 human `task submit`
  返回 409（不能绕过步骤状态机）。

### 3.2 代提问题如何复核

有看板权限的提交人先保存草稿，从问题详情关联「专业核实」或「独立复核」。已提交的问题先退回。分析人员和复核人员通过各自的处理入口记录结论，无需增加看板写权限。处理人收到 @ 消息后仍需正式记录判断，聊天答复不能代替签署。

已关联的事项收到新异议或受审内容变更后，原结论失效，由分析负责人重新核实。需要独立复核时，排除参与过本项判断和修改的人员。核实完成后由指定提交人提交。更换提交人保留原创建者。未结的已授权关联事项阻止问题板收口。没有登记复核的旧问题沿用原流程。详见[操作示例](v1.89/QUALITY_REVIEWS.md)。

## 4. Cindy 规划

启用问题板后，Cindy 在 `PLANNING_PROTOCOL` 中收到额外要求：

1. 若任务满足首次规划澄清条件，先完成澄清与任务简报确认（或由 human 跳过）；
2. 优先从用户勾选的角色中寻找审核/审计/安全/测试类角色作为 reviewer；
3. 没有合适角色时，绑定现有合适角色（写审计），或提交 `role_suggestion` 让 human 批准新建；
   pending 角色建议解决前不能批准 workflow；
4. 用 `anvil task reviewers <task-id> --assignees <role>` 指定；
5. workflow 必须覆盖 reviewer：flat steps 优先给 reviewer 的步骤 `gate=1`；
   plan_slices/loop 内禁止 gate（服务端拒绝 loop body `gate=true`），由任务最终评审承担 human 审核；
6. 不允许静默启用一个无人填写的问题板；
7. 已确认简报的 acceptance 必须在静态步骤或 loop 阶段的出口准则中覆盖，或在草案根级
   `deferred` 写明理由；未覆盖的草案在创建/编辑/审批时返回 409（v1.65.0）。

## 5. API

前缀 `/api/v1`：

```
GET    /tasks/{tid}/findings/schema
GET    /tasks/{tid}/findings/summary         含 gating/auto_pass/human_can_complete/review_ready/final_summary
GET    /tasks/{tid}/findings?status=&severity=&risk_type=&q=
POST   /tasks/{tid}/findings                       reviewer，创建草稿
GET    /tasks/{tid}/findings/{fid}
PATCH  /tasks/{tid}/findings/{fid}                 reviewer，draft/changes_requested
POST   /tasks/{tid}/findings/{fid}/submit          reviewer，完整校验
POST   /tasks/{tid}/findings/{fid}/confirm         human
POST   /tasks/{tid}/findings/{fid}/false-positive  human
POST   /tasks/{tid}/findings/{fid}/request-changes human，退回分析负责人，未关联复核时退回作者
POST   /tasks/{tid}/findings/{fid}/reopen          human，推翻已决策结论
POST   /tasks/{tid}/findings/{fid}/withdraw        reviewer（指定提交人或未关联时的作者撤回 submitted）
POST   /tasks/{tid}/findings/{fid}/contest         reviewer，对他人提交的问题提异议，按 3.2 路由
POST   /tasks/{tid}/findings/{fid}/resubmit        reviewer，指定提交人或未关联时的作者在 changes_requested 后重交
DELETE /tasks/{tid}/findings/{fid}                 reviewer（draft）或 human
POST   /tasks/{tid}/findings/batch/preview         human，查看可批量确认的非 gating findings
POST   /tasks/{tid}/findings/batch/confirm         human，批量确认非 gating findings
POST   /tasks/{tid}/findings/complete              reviewer，或无 reviewer 且全部已决时 human
POST   /tasks/{tid}/findings/reopen                human
POST   /tasks/{tid}/reviewers                      planner/onboarding/human
DELETE /tasks/{tid}/reviewers/{role}               human；不能删最后一个
POST   /tasks/{tid}/review                         human；approve:true/false（驳回可带
                                                   feedback、target_slice_id、target_step_id、
                                                   rework_targets、acceptance_criteria）
```

`POST /tasks/{tid}/issue-board/enable` 已移除（404/405）；`PATCH /tasks/{tid}` 传
`issue_board_enabled: true` 返回 409。

submit 缺字段返回 422，`detail.missing_fields` 列出待补字段；task review 闸门返回 409
（含可执行 blocker 说明）。写操作全部走 `assert_task_read` + reviewer/human 校验；
reviewer 也算任务可读参与者。

## 6. CLI 与前端

- CLI：`anvil finding template|add|update|submit|list|show|complete|delete`，
  `anvil task reviewers`，`anvil task create --issue-board`。详见 `docs/cli-reference.md` §5.2。
- 前端：
  - 新建任务勾选「启用问题板（安全审计 findings）」，**默认勾选**，可取消；
  - 任务档案侧栏不再提供后启用入口：已启用显示状态/审查者/提示并打开问题板页签；
    未启用则隐藏问题板面板；
  - 任务详情条件显示「问题板」页签，待确认/gating 数量徽标；支持
    `/tasks/{id}?tab=findings&finding={fid}` 深链；
  - 页签内展示 board 状态（审查者已完成 / 空板自动放行 / 待人工结单 / 分析进行中）、
    reviewer、总数/待确认/阻断级待决/已确认/误报统计、筛选与搜索、finding 列表；
  - 无 reviewer 且全部 finding 已决时显示「人工完成问题板」按钮，填写必填最终汇总；
  - 右侧抽屉展示全部字段分组（定位 / 触发 / 分析 / 攻击路径 / PoC / 修复 / 决策记录），
    human 可确认真实、标记误报、要求重新评估、推翻结论；
  - `in_review` 横幅与后端最终评审口径对齐：空板自动放行、H6 低风险不阻断、
    阻断级 findings 未决/问题板未就绪时禁用「通过」并显示可操作提示；驳回弹窗收集
    反馈并路由到物理切片会话；
  - 收件箱问题板确认：**独立 `board` 桶**（「问题板确认」），不出现在「全部」/主待决策
    列表；每个 `in_review` 任务至多一条 `finding_board` **最终汇总卡**（标题
    `问题板待确认 — {任务标题}`，展示 reviewer 写入的 `board.summary` / 汇总数量/状态）；
    执行/收集中间阶段不生成 per-finding / 问题板 / review 中间卡；空板自动放行不出卡；
    无 board 行的遗留任务在最终阶段也只合成一张汇总卡；`archived`/`done`/`closed`
    任务不出卡。
- 收件箱 L4 通知（普通 `@human` 通知、SLA 提醒等）不进入 `/inbox`，前端不提供「通知」
  页签；`/human-todos` 与时间线保留治理/审计记录。

## 7. 数据与迁移

`schema.issue_board_v1` 一次性迁移：

- `tasks.issue_board_enabled INTEGER NOT NULL DEFAULT 0`
- `task_reviewers(task_id, role_slug, source, added_at)`
- `task_finding_boards(task_id, status, summary, created_at, completed_by, completed_at,
  reopened_by, reopened_at, updated_at)`
- `task_findings(...)` + `idx_task_findings_task_status`、`idx_task_reviewers_role`

任务删除级联删除三张表；启动时 `_cleanup_orphans` 清理无主记录。

v1.87.7 **无 schema 变更**（`SCHEMA_VERSION=5` 不变）：仅移除后启用入口/服务逻辑，
新增 `FindingSummaryOut` additive 字段与 `ReviewIn.target_slice_id`/`target_step_id`；
存量已启用问题板数据无需迁移，继续可读可写。

## 8. 测试

- `tests/test_migrations_issue_board.py`：空库 / v1.30.9 升级 / 幂等。
- `tests/api/test_issue_board_api.py`：端到端、PoC 豁免与误报、批量确认、空板自动放行、
  reviewer 绑定空板显式完成、human 安全结单/不安全状态拒绝、退回重评、inbox 单张汇总卡、
  workflow 覆盖 reviewer、flag/reviewer 权限。
- `tests/api/test_issue_board_enable.py`：后启用入口已移除（404/405）、PATCH 不能后启用
  （409）、存量已启用任务继续可读可写。
- `tests/api/test_review_feedback_routing_api.py`：终审驳回路由默认最后分析切片、显式
  物理 slice/loop cycle 目标、无效/歧义目标 fail closed、workflow 定义不变、反馈 run
  活跃时阻止 `task submit` 绕过、直接任务/无物理切片回退。
- `tests/test_board_facts.py` / `tests/test_human_wait.py` / `tests/test_findings_readiness.py`
  / `tests/test_task_readiness.py` / `tests/test_task_closeout.py`：BoardFacts 矩阵、
  空板自动放行、人工安全结单、H6/5B gating、死路卡抑制、无 reviewer 非平台恢复。
- `tests/test_workflow.py`：workflow/问题板完成顺序、reviewer 必须被 workflow 覆盖。
- `tests/cli/test_cli_contract.py`：finding 命令映射、模板字段、`--issue-board` 透传。
- `tests/test_task_execution_gates.py`（service）与
  `tests/api/test_task_execution_gates_api.py`：活跃澄清/`plan_first`/planning_conflict
  对 claim/submit/planner 的门控。
- 前端：`src/issueBoard.test.ts`、`src/inboxLayout.test.ts`、`src/api/tasks.test.ts`。
- v1.87.7 交叉覆盖见验收基线区域 ㉓（`dev/scripts/verify-acceptance.sh --list`）。
