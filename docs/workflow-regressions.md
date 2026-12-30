# 工作流历史故障复测

发布分支的后端 CI 在原有四个分片中复测已登记的故障。每次使用当前提交中的测试和代码，不复用以往的成功记录。合并前应等待全部分片通过。

## 本地运行

在仓库根目录使用已安装 `dev/backend/requirements-ci.txt` 和 `dev/agentcli` 的 Python 环境。

```sh
python dev/scripts/workflow_regressions.py
```

第一份清单 [historical_regression_map.json](../dev/contracts/historical_regression_map.json) 沿用已有 49 条历史记录中的后端测试，包含重启、配额、等待人工、证据有效性、任务终止、异步投递和故障注入等场景。前端引用仍由原来的前端与验收 CI 执行。第二份清单 [workflow_regressions.json](../dev/contracts/workflow_regressions.json) 记录本轮 13 组运行时问题，以及历史索引中 33 个主题关联的 32 个测试文件。主题的 `related_issues` 是检索线索。463 条索引包含设计和需求，主题测试只验证相关行为，无法证明每个编号均有独立复现。多个条目共享同一用例时只执行一次。

本轮基线是 748 个去重后的后端测试函数。上面的命令和 CI 后端分片都会启用 `ANVIL_PERF=1`，包含固定历史数据集的性能测试。普通 pytest 运行继续保留仓库原有的按需性能测试设置。

## 现象与复测入口

| 场景 | 关键判定 | 代表文件（dev/tests） |
|---|---|---|
| C09 父回合 idle、内存压力、子代理迟到 | 在确认有后台工作时不回收、不消耗唤醒，过期保护有界 | test_step_watchdog.py、test_subagent.py |
| C10 同进程跨 run 恢复 | 合法接续保留原工作期限和回执归属，不同任务、步骤、进程或失效租约不继承 | test_runtime_continuity.py |
| C10 空转、流中断、迟到成果 | 明确未执行的空转与有效工具动作分开结算，故障有界处理，旧 run 无权提交 | test_wake_accounting.py、test_workflow_incidents.py |
| S3 旧失败与 #528 待办异常 | 自动扫描不重开终止失败，人工重试只生效一次，来源错配不误关 | test_workflow_incidents.py、test_step_wake_budget.py |
| #527 旧写入、取消与提交竞态 | 清理未知时不得自动重派，过期事件不能覆盖新执行 | test_attempt_cleanup.py、graph/test_state_cas.py |
| 暂停、重启、供应商故障 | 区分重启和业务失败，保留预算与人工控制 | test_unified_durable_recovery.py、test_lease_outage_resilience.py |
| 重复委派与父子关联 | 重复请求不重复建单，旧执行不阻塞父步骤 | api/test_delegation.py、api/test_delegation_request.py |
| 角色占满、独立分支饥饿 | 派发前重新检查容量，其他可用角色仍可推进 | test_dispatch_plan.py |
| 增量上下文、交接、管道阻塞 | 成功投递后确认交接，失败不推进游标，不影响其他角色 | test_delivery_queue.py、test_context_delivery.py、test_delivery_writer.py |
| 跨轮次与证据错配 | 必须使用所属任务、物理执行和当前证据 | test_v189_reconciliation.py、test_slice_evidence_runtime.py |

## 运行时决策

1. 调度器先检查人工决策、委派、重启恢复和在途投递。探测已知进程连续失败时先等两个 idle 周期且至少等待 30 秒，之后转人工核查，期间不扣唤醒额度。
2. 自动恢复只接续同一进程、同一执行范围且租约前后相邻的已确认子任务。保持原静默期限与总期限。子任务的回执仍归原 run。已接续的子任务全部成功时，按新 run 的唯一键登记一次继续执行请求。投递时复查步骤、run 与租约。旧 run 无权提交，新 run 仍需正常验收。
3. 看门狗唤醒先预扣，再按请求标识结算。确实未投递，或有完整零用量回执且无动作、输出或错误时退回一次额度，保留冷却间隔。用量缺失、相互矛盾或回执丢失时保守保留预扣。连续三次确认空转或投递失败升级为 `wake_delivery_exhausted`，不再自动循环。可查审计记录 `step_nudge_settled`。
4. 步骤失败和回队时校验当前绑定。旧执行遗留的 shell 或 monitor 写入尚未确认停止时，不允许自动重派或人工重试。恢复提示要求核对检查点与已有成果。原生子任务等待依赖活进程，服务重启后不能凭磁盘文件重建子任务身份。

## 旧写入回执丢失

运维先停止服务，核实所有旧写入进程已退出，并检查工作区和实际证据。以下脚本只能核对数据库中的归属、状态、租约、投递与未结束记录，无法替代进程核查。只用于仍绑定该 run 的失败步骤。没有未结束记录时无需运行。

在仓库根目录设置已有数据库路径及对应的工作流、物理步骤和 run 标识。首次调用只读，返回待核查数量及本次快照的 `review_token`。

```sh
python dev/scripts/review_step_cleanup.py --db "$DB" --workflow "$WF" --step "$STEP" --run "$RUN"
```

仅在独立核实写入全部停止后，才可使用对应令牌和不含密钥的工单引用执行确认。

```sh
python dev/scripts/review_step_cleanup.py --db "$DB" --workflow "$WF" --step "$STEP" --run "$RUN" --confirm-stopped "$TOKEN" --evidence "$TICKET"
```

待核查集合变更会使原令牌失效。确认只清除该 run 的未结束标记并记录 `step_cleanup_verified`，步骤保持失败。服务恢复后，由操作人决定是否重试并按当前标准重新验证交付物。

## 判定与维护

[复测插件](../dev/scripts/workflow_regressions.py) 按 CI 的同一分片算法分配必测函数。每个测试实例从 pytest 收集时就登记。缺文件、函数未收集、参数实例被过滤、任一阶段没有完成、跳过、预期失败或意外通过都不能满足门禁。失败输出的 `NOT PASSED` 行包含故障编号和 pytest 节点，便于单独定位。单个节点复现通过后，应再次执行完整复测命令。

PR 的质量检查还会读取目标提交的清单，逐项比对故障编号和后端测试函数。即使测试总数未减少，替换、删除既有对应关系也会失败。

新事故先提交能在旧行为下失败的独立用例，使用临时数据库和受控进程，不依赖生产凭据。将函数按 `tests/test_file.py::test_name` 登记在第二份清单中，所有参数组合一并复测。新增事故专用文件时，同步扩展 [登记完整性测试](../dev/tests/test_workflow_regression_gate.py) 的文件列表。禁止通过跳过用例或删除登记绕开失败。对生产环境特有的证据和执行条件，另行记录现场核查结果。

该门禁验证已登记的后端场景。它不读取线上工作区，不执行真实审计或重启服务，也不能从自动化用例推断具体生产任务已提交成功。
