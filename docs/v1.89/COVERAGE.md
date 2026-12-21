# v1.89 术语与回放索引

R02 的第一步是把每个词条定位到具体业务动作。序号按本地 GLOSSARY.md 的三级标题顺序计数，保留同名条目的不同语境。下列范围覆盖 1 到 128。测试名相对 dev/tests，以 test_ 开头、.py 结尾。每行指向一组已有行为测试。表中最后一列仍需逐词录制、脱敏并补齐断言，不能据此表宣布 128 项验收通过。

| 词条序号 | 业务动作 | 测试入口 | 待对照行为 |
|---|---|---|---|
| 1–14 | 澄清简报、确认与规划 | clarify_invariants_e2e、brief_version_pin | 阻塞项、过期版本、强制收束后可否规划 |
| 15–21 | Workflow、Step、Slice、Cycle 和 Loop | loop_replay_189、cycle_validation | 串并行、返工、关联准则和最终汇合 |
| 22–34 | 上下文、决策、清单与归属 | v18x_context_packet、decision_packet、context_manifest | 归属变化、材料不足、人工答复的前后投影 |
| 35–39 | 交付、嵌套验证、集成、模板与 Meeple | v18x_template_v2、loop_expansion_deps | 旧模板角色映射和子循环依赖 |
| 40–49 | 工作流就绪、人工待办、收件箱与经验整合 | task_execution_gates、human_todos、lesson_consolidation | 门控变化和独立分支的可派发性 |
| 50–57 | 逻辑步骤、切片拆分、工作集与角色 | canonical_split_plan_paths、subagent | 多轮执行中来源、首片与角色快照一致 |
| 58–59 | 流程强度和下限 | workflow_weight | 人工决定、只读意图与嵌套风险的优先级 |
| 60–70 | 红校验、锁定集合、证据与候选 | slice_spec_red_run、slice_replan、v18x_evidence_release | 工具故障与合法红区分，候选更新后旧证据失效 |
| 71–77 | 挂起、角色门和提及路由 | unified_durable_recovery、mention_lifecycle、mention_intent | 重启、撤销、重复投递与授权变化 |
| 78–90 | 交付物、问题板和终审 | deliverable_contract、findings_readiness、findings_wake_scope | 过程文件、空板、人工结单与反馈流向 |
| 91–96 | 工具开关、Cindy、角色与评价 | rollback_flags、role_effort、role_evaluation | 角色覆盖与评价写入边界 |
| 97–106 | 发布快照、角色名单、验证者和自然人 | workflow_snapshot_map、workflow_handoff_189、role_boundaries | 快照固定、独立验证和拒绝越权 |
| 107–118 | 沙箱、能力、环境与结果 | sandbox_policy、sandbox_instances、sandbox_env | 平台降级、能力缺失和来源证明 |
| 119–128 | 工作项、地址、槽、会话、执行与交付 | work_items、v18x_session_slots、v18x_replies | 回复 Run、叶子项、Attempt 变化后的隔离和恢复 |

[历史回归清单](../../dev/contracts/historical_regression_map.json) 有 49 条映射，涵盖 21 个分类。运行 dev/scripts/verify-acceptance.sh 复核。补录时分别保留原始顺序和规范化后的可观察结果。新旧 ID 用同一映射，时间戳需保留相对顺序、截止和重试语义。不得把审批者、证据归属、权限、内容哈希或派发次数作为可忽略字段。真实任务文本、日志、令牌与副本不得提交。
