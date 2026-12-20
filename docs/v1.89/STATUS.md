# v1.89 实施记录

[方案](SPEC.md) · [27 张票](TICKETS.csv) · [基线审查](REVIEW.md)

| 票 | 状态 | 已验证及下一步 |
|---|---|---|
| R01 | 基线已冻结 | 对 f1efa9d0 两次导出 [inventory.csv](inventory.csv) 字节一致。1,781 个条目，716 个生产源文件，258,154 行。每批按同一口径复算，并人工审查范围外的新逻辑。 |
| R02 | 进行中 | 留存历史探针及原行为，尚缺全量术语、历史故障和脱敏负载回放。 |
| R03 | 局部基线 | [本次结果](execution-f1efa9d0.json) 取自原提交的干净归档。端到端时延、资源饱和点及不可优化等待未测。 |
| C01 | 部分完成 | 修正小任务角色绑定、汇总与并发规则。对直接依赖生产计划且缺少所关联 Loop 的普通步骤，board validate 返回 planning_warnings，CLI 显示待核对项。通过中间节点已等待的 Loop 不重复提示。不改写图。尚未强制全量汇总声明。 |
| C02 | 部分完成 | Template v2 预检、创建、修改、审批逐条核对独立验证。拒绝失效引用和未关联验收。仍按规范化文本比较，可能误拒同义表达或误认同名异义。跨版本稳定标识、修订及拆分计划全路径追溯待做。 |
| C03 | 部分完成 | 含步骤级 Loop 的流程不再自动判轻。开发审计日志可使用 Git，显式只读约束优先。author 与 auth 区分。关键词仍是启发式推断，后续用结构化交付范围替代。 |
| C04 | 部分完成 | 新工作流中 high、critical 或不可逆的决策要求 human 或 joint。旧模板仍可读取。派发与评审共用权限计算。待验证修订及重启后的完整审批链。 |
| C05 | 部分完成 | 同一执行、角色和 Attempt 的冷轮换核对输入摘要。输入变化、记录损坏或上次交付被阻止时要求重新核对。待补持久化未决项、已确认动作与外部幂等对账。 |
| C06 | 首轮离线回放 | 8 类 × 3 种场景，预检与实际建草案均有断言。待补多 Cycle 的真实执行时序、模型重复试验和独立复核。 |
| C07 | 隔离中 | 本地 release/v1.88 与 fix/v1.88.3-workflow-recovery 仍指向 f1efa9d0。后者有未提交变更，重叠文件为 context_packet.py、test_v18x_context_packet.py 和 test_prompt_snapshot.py。待其提交后再做兼容验证。 |
| R04–20 | 待实施 | 依赖与删除条件见票表。 |

## 第二批变更

- b2795a36 修正验收矩阵。引用一份证据只覆盖验证者实际检查的条目。未延期的确认验收缺少对应行时返回 brief_evidence_unlinked。Cindy 的提示要求生产者与独立验证者同时引用验收原文。仍支持明确延期和已有的人工知会路径，代理不能自行添加知会标记。旧草案若仍待批准，可能需要重新编辑。已批准的历史定义不回写。
- 54aacec5 复用地址解析已读取的 Run、Slice，热恢复不再取冷启动的 Cycle、依赖和旧版拆分数据。冷轮换的清单只追加摘要。提示可列同一执行范围的评论数，不复制评论正文，也不据此设置恢复成功或批准。此改动未证明能消除历史上的 context_rotation_loop。
- [回放用例](../../dev/tests/test_planning_replay_189.py) 涵盖软件、游戏、测试设计、测试执行、安全记录、范围复核、白盒 fuzz 报告归档和可靠性复盘。合法样本进入 pending，错配证据与越权决策样本在写入前失败。所有样本都是合成的扁平草案，安全类只处理报告与范围信息。

## 性能和删减

[Loop 探针](packet_probe.py) 使用首片已发布工作集的第二片。每个版本从 git archive 导出 dev，把探针复制到归档的 dev/tests/test_packet_probe.py，在归档根执行 dev/scripts/test.sh -q -s tests/test_packet_probe.py。设置 PYTHON 指向开发虚拟环境解释器。两版冷包的六个区块和热包的 task_state 名称与顺序一致，没有比较全文字节。

| 同一次进程内 5 次组包的 SQL 语句数 | 42ef7442 | 54aacec5 |
|---|---|---|
| 冷启动 | 56、53、53、53、53 | 54、51、51、51、51 |
| 热恢复 | 23、23、23、23、23 | 18、18、18、18、18 |

固定基准为 20 Run、80 Step，预热 3 次后采样 50 次。下表耗时为 p95，单位 ms。后两行从独立提交归档的 dev 目录按 SPEC 第 6 节复测。两版同一批合成种子均有两项 task_in_review_run_open 对账差异，应另设健康样本。

| 提交及原始报告 | 调度 tick | 上下文组装 | 不变量审计 | 混合读取 | 调度 / 组装平均 SQL |
|---|---:|---:|---:|---:|---:|
| [f1efa9d0](execution-f1efa9d0.json) | 24.02 | 11.30 | 2.65 | 4.90 | 1,688 / 134 |
| [42ef7442](execution-42ef7442.json) | 22.86 | 10.71 | 3.51 | 4.48 | 1,688 / 134 |
| [54aacec5](execution-54aacec5.json) | 23.45 | 10.81 | 2.62 | 4.61 | 1,688 / 134 |

单组结果中调度、上下文和读取尾延迟均略高于上一批。另一次从工作树根执行时调度平均 1,692 条 SQL，差异原因未确定。现有数据只能确认特定 Loop 组包的查询减少，端到端收益未测。

按 inventory.py 对提交归档复算，第一批生产代码净增 69 行至 258,223 行。第二批规划与审批净减 8 行，运行上下文净增 64 行，合计 716 个生产源文件、258,279 行。累计净增 125 行。距目标上限 129,056 行仍需净减 129,223 行。

## 验证和回退

第二批扩展回归通过 721 项，随后追加待审草案、延期和省略决策权限 3 项测试，所在文件复跑 16 项通过。去重共 724 项。复跑命令如下。

    dev/scripts/test.sh -q tests/test_planning_guards_189.py tests/test_evidence_contract_planning.py tests/test_v18x_template_v2.py tests/test_prompt_snapshot.py tests/test_workflow_weight.py tests/test_board_plan_first.py tests/test_plan_slices_consumer.py tests/test_planning.py tests/test_planning_roster.py tests/test_context_assembler.py tests/test_v18x_context_packet.py tests/test_brief_verification_landing.py tests/test_brief_workflow_criteria.py tests/test_draft_brief_version.py tests/test_autonomy_prompts.py --tb=short tests/test_definition_contract.py tests/test_evidence_contract_split_plan.py tests/test_dispatch_plan.py tests/test_decision_packet.py tests/test_decision_scheduler.py tests/test_slice_evidence_runtime.py tests/test_v18x_split_plan.py tests/test_loop_expansion_deps.py tests/test_context_manifest.py tests/test_context_preflight.py tests/test_context_delivery.py tests/test_v18x_context_budget_perf.py tests/test_context_explain.py tests/test_v18x_context_expand.py tests/api/test_template_meeple_workflow.py tests/test_context_budget.py tests/test_context_budget_runtime.py tests/test_planning_replay_189.py tests/test_planning_eval.py tests/test_planning_feedback.py tests/test_board_facts.py tests/test_v18x_evidence_expand.py tests/test_v18x_evidence_release.py tests/test_context_router.py tests/test_context_remediation.py tests/test_context_fit_r0.py tests/test_context_fit_r1.py tests/test_context_fit_r2.py tests/test_context_fit_r4.py

另通过 dev/scripts/check-contracts.sh 的 18 组漂移检查、历史回归清单、分片分配、性能与稳定性门禁、前端类型检查和 903 项前端测试。导入边界与 git diff --check 通过。未运行全量后端分片、真实模型、外部任务或长期负载。

无数据库迁移或部署。需要回退时先撤销 54aacec5，再撤销 b2795a36 即回到第一批。旧清单没有摘要时会提示重新核对，历史工作流与审批记录保持原样。
