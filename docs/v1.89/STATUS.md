# v1.89 第一批实施记录

[方案](SPEC.md) · [27 张票](TICKETS.csv) · [基线审查](REVIEW.md)

| 票 | 状态 | 已验证及下一步 |
|---|---|---|
| R01 | 基线已冻结 | 对 f1efa9d0 两次导出 [inventory.csv](inventory.csv) 字节一致。1,781 个条目，716 个生产源文件，258,154 行。每批按同一口径复算，并人工审查范围外的新逻辑。 |
| R02 | 进行中 | 留存历史探针及原行为，尚缺全量术语、历史故障和脱敏负载回放。 |
| R03 | 局部基线 | [本次结果](execution-f1efa9d0.json) 取自原提交的干净归档。端到端时延、资源饱和点及不可优化等待未测。 |
| C01 | 部分完成 | 修正小任务角色绑定、汇总与并发规则。对直接依赖生产计划且缺少所关联 Loop 的普通步骤，board validate 返回 planning_warnings，CLI 显示待核对项。通过中间节点已等待的 Loop 不重复提示。不改写图。尚未强制全量汇总声明。 |
| C02 | 部分完成 | 新建和修改 Template v2 草案时拒绝混入有效引用的失效文本。保留历史展开行为。未延期的验收若缺少同名且被验证的证据行则提示。矩阵的 ok 仍仅描述现有契约。名称比较可能误报同义项，也无法排除同名不同义。下一步建立版本化关联，先对照再强制。 |
| C03 | 部分完成 | 无显式权重时，含步骤级 Loop 的流程不再被当作轻量扁平流程。仍待分离交付意图与标题关键词。 |
| C04–07、R04–20 | 待实施 | 后续按清单依赖实施。当前工作树不包含 1.88.3 的未提交修复。 |

## 性能和删减

20 Run、80 Step，预热 3 次后采样 50 次。调度 tick、上下文组装、不变量审计、混合读取的 p95 分别为 24.02、11.30、2.65、4.90 ms。前两者平均分别 1,688、134 条 SQL。合成种子报告两项 task_in_review_run_open 对账差异，保留原始样本，不代表在线数据状态。后续需要健康样本与故障样本分组测量。第一批生产代码净增 69 行，合计 258,223 行，距目标尚需净减 129,167 行。端到端收益未测。目标上限 129,056 行，所有新生产代码计入总额。

## 验证和回退

当前自动化覆盖包括失效引用、旧数据展开、证据名称缺口、同源双 Loop 的间接依赖、CLI JSON 与文本展示以及嵌套权重。基线探针中的旧断言仅在 f1efa9d0 执行。新回归使用 dev/tests/test_planning_guards_189.py，无真实模型、线上数据库或外部任务操作。

    dev/scripts/test.sh -q tests/test_planning_guards_189.py tests/test_evidence_contract_planning.py tests/test_v18x_template_v2.py tests/test_prompt_snapshot.py tests/test_workflow_weight.py tests/test_board_plan_first.py tests/test_plan_slices_consumer.py tests/test_planning.py tests/test_planning_roster.py tests/test_context_assembler.py tests/test_v18x_context_packet.py tests/test_brief_verification_landing.py tests/test_brief_workflow_criteria.py tests/test_draft_brief_version.py tests/test_autonomy_prompts.py --tb=short

本批 283 项测试通过。导入边界、9 组文档漂移、OpenAPI 摘要和 git diff --check 通过。未执行全仓分片、前端和真实模型端到端测试。没有迁移或发布操作。按提交逆序退回本批代码即可恢复原校验与提示，保留已批准历史，不对运行中的工作流强行重新编排。
