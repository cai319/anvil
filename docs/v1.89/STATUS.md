# v1.89 实施记录

[方案](SPEC.md) · [27 张票](TICKETS.csv) · [基线审查](REVIEW.md) · [多 Agent 兼容性检查](COLLABORATION.md)

| 票 | 状态 | 已验证及下一步 |
|---|---|---|
| R01 | 基线已冻结 | 对 f1efa9d0 两次导出 [inventory.csv](inventory.csv) 字节一致。1,781 个条目，716 个生产源文件，258,154 行。每批按同一口径复算，并人工审查范围外的新逻辑。 |
| R02 | 进行中 | 留存历史探针及原行为，尚缺全量术语、历史故障和脱敏负载回放。 |
| R03 | 局部基线 | 已冻结[早期基线](execution-f1efa9d0.json)，新增 4 个工作流等待审批的独立调度测试。端到端时延、资源饱和点及不可优化等待未测。 |
| C01 | 部分完成 | 修正小任务角色绑定、汇总与并发规则。对直接依赖生产计划且缺少所关联 Loop 的普通步骤，board validate 返回 planning_warnings，CLI 显示待核对项。通过中间节点已等待的 Loop 不重复提示。不改写图。双 Cycle 已覆盖并行汇合、缺失材料与证据。尚未强制全量汇总声明。 |
| C02 | 部分完成 | Template v2 预检、创建、修改、审批逐条核对独立验证。拒绝失效引用和未关联验收。仍按规范化文本比较，可能误拒同义表达或误认同名异义。跨版本稳定标识、修订及拆分计划全路径追溯待做。 |
| C03 | 部分完成 | 含步骤级 Loop 的流程不再自动判轻。开发审计日志可使用 Git，显式只读约束优先。author 与 auth 区分。关键词仍是启发式推断，后续用结构化交付范围替代。 |
| C04 | 部分完成 | 新工作流中 high、critical 或不可逆的决策要求 human 或 joint。旧模板仍可读取。派发与评审共用权限计算。待验证修订及重启后的完整审批链。 |
| C05 | 部分完成 | 同一执行、角色和 Attempt 的冷轮换核对输入摘要。输入变化、记录损坏或上次交付被阻止时要求重新核对。恢复预算与状态、审计一起提交。重开数据库后已验证未决人工请求、失效唤醒及改派保护。待补通用未决项、已确认动作与外部幂等对账。 |
| C06 | 离线回放 | 8 类 × 3 种场景，预检与实际建草案均有断言。已补双 Cycle 两种完成顺序和原有多 Agent 交接对照。待补真实模型重复试验和独立复核。 |
| C07 | 隔离中 | 本地 release/v1.88 与 fix/v1.88.3-workflow-recovery 仍指向 f1efa9d0。后者有未提交变更，重叠文件为 context_packet.py、runs.py、evidence.py、test_evidence.py、test_v18x_context_packet.py 和 test_prompt_snapshot.py。优先核对证据自动补全。待其提交后再做兼容验证。 |
| R04–20 | 主体待实施 | 已局部处理 R07 的派发准备、R08 的恢复事务、R09 的批量投影、R11 的自动证据归属和 R12 的等待查询。仅修复已复现的路径，完整验收和删旧条件仍见票表。 |

## 第二批变更

- b2795a36 修正验收矩阵。引用一份证据只覆盖验证者实际检查的条目。未延期的确认验收缺少对应行时返回 brief_evidence_unlinked。Cindy 的提示要求生产者与独立验证者同时引用验收原文。仍支持明确延期和已有的人工知会路径，代理不能自行添加知会标记。旧草案若仍待批准，可能需要重新编辑。已批准的历史定义不回写。
- 54aacec5 复用地址解析已读取的 Run、Slice，热恢复不再取冷启动的 Cycle、依赖和旧版拆分数据。冷轮换的清单只追加摘要。提示可列同一执行范围的评论数，不复制评论正文，也不据此设置恢复成功或批准。此改动未证明能消除历史上的 context_rotation_loop。
- [回放用例](../../dev/tests/test_planning_replay_189.py) 涵盖软件、游戏、测试设计、测试执行、安全记录、范围复核、白盒 fuzz 报告归档和可靠性复盘。合法样本进入 pending，错配证据与越权决策样本在写入前失败。所有样本都是合成的扁平草案，安全类只处理报告与范围信息。

## 第二批性能和删减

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

## 第二批验证和回退

第二批扩展回归通过 721 项，随后追加待审草案、延期和省略决策权限 3 项测试，所在文件复跑 16 项通过。去重共 724 项。复跑命令如下。

    dev/scripts/test.sh -q tests/test_planning_guards_189.py tests/test_evidence_contract_planning.py tests/test_v18x_template_v2.py tests/test_prompt_snapshot.py tests/test_workflow_weight.py tests/test_board_plan_first.py tests/test_plan_slices_consumer.py tests/test_planning.py tests/test_planning_roster.py tests/test_context_assembler.py tests/test_v18x_context_packet.py tests/test_brief_verification_landing.py tests/test_brief_workflow_criteria.py tests/test_draft_brief_version.py tests/test_autonomy_prompts.py --tb=short tests/test_definition_contract.py tests/test_evidence_contract_split_plan.py tests/test_dispatch_plan.py tests/test_decision_packet.py tests/test_decision_scheduler.py tests/test_slice_evidence_runtime.py tests/test_v18x_split_plan.py tests/test_loop_expansion_deps.py tests/test_context_manifest.py tests/test_context_preflight.py tests/test_context_delivery.py tests/test_v18x_context_budget_perf.py tests/test_context_explain.py tests/test_v18x_context_expand.py tests/api/test_template_meeple_workflow.py tests/test_context_budget.py tests/test_context_budget_runtime.py tests/test_planning_replay_189.py tests/test_planning_eval.py tests/test_planning_feedback.py tests/test_board_facts.py tests/test_v18x_evidence_expand.py tests/test_v18x_evidence_release.py tests/test_context_router.py tests/test_context_remediation.py tests/test_context_fit_r0.py tests/test_context_fit_r1.py tests/test_context_fit_r2.py tests/test_context_fit_r4.py

另通过 dev/scripts/check-contracts.sh 的 18 组漂移检查、历史回归清单、分片分配、性能与稳定性门禁、前端类型检查和 903 项前端测试。导入边界与 git diff --check 通过。未运行全量后端分片、真实模型、外部任务或长期负载。

无数据库迁移或部署。需要回退时先撤销 54aacec5，再撤销 b2795a36 即回到第一批。旧清单没有摘要时会提示重新核对，历史工作流与审批记录保持原样。

## 第三批变更

- 0d3f5ef7 合并轮换、溢出和会话丢失的资格判断与恢复写入。保留各自的计数、上限和错误分类。队列在出队、上下文切换后及渲染后重新核对 Run 状态、步骤当前归属及未答复的决策。最后一次核对与标记投递开始在同一写事务内。进程输入仍在提交后完成，外部写入与数据库之间可能中断。同一 Run 的旧进程回调也没有通用的代次标识。
- f404cec9 对带契约的运行时 Loop 提前检查每个 Cycle 的材料。缺少材料时兼容已有定义和可用的 entry。直接指定的必读材料须有摘要或归档引用。无可用材料的计划在保存或转人工前退回。生产步骤自动补证只查本次 Run 的工作树及沙箱作业。共享交付件需显式提交引用，显式引用的来源仍需复核。无契约的旧版流程保持原路径。
- 按 Loop 批量读取材料和已发布契约，合并范围、交付件与契约的更新。全部摘要校验成功后才写入有变化的字段。原有计划若缺少必需输入或依赖共享报告自动补证，可能需要补齐材料或显式提交文件。

### 多 Agent 协作验证

[用例、验证边界及命令](COLLABORATION.md)覆盖原有工作流和新增保护。对 f1efa9d0 与本批分支逐项比对 191 项，均通过，其中 189 项来自原有测试，另 2 项为复用原有工作流的交接回放。原有工作流的 PM 审批、开发与测试并行、回归汇合、角色版本固定、重开数据库与最终送审在两种提交顺序下都成立。双 Cycle 的两条评审可以重叠执行，必须同时满足依赖、工作集及各自证据要求。

运行图、队列与恢复最后复测分别通过 168、110、281 项。协作及工作流组通过 525 项，跳过 2 项。API 组通过 212 项。另启用 ANVIL_PERF=1 的隔离与运行模型组通过 125 项，包含之前跳过的 200 Slice 隔离用例，检测到的跨片泄漏为 0。规划、上下文和证据补充组通过 421 项。真实模型评测未配置。各组有交集。契约脚本通过漂移检查 18/18、历史回归清单、分片分配、性能与稳定性门禁、前端类型和 903 项测试。未运行全量后端分片、真实 CLI 模型或线上任务。

### 第三批性能和删减

[探针](cycle_probe.py)和[原始纳秒样本](cycle-results.json)比较 184c149a 与 f404cec9。分别用 git archive 导出 dev，把探针复制到各自 dev/tests/test_cycle_probe.py，设置 PYTHON 指向同一开发解释器，在归档根运行 dev/scripts/test.sh -q -s tests/test_cycle_probe.py。配对 1–5 每轮互换两版执行顺序。每个操作单独跟踪一次 SQL，关闭跟踪，预热 3 次，采样 50 次。表中为各轮第 48 小耗时的中位数，单位 ms。每个 Cycle 有两个 Slice。配对 0 是提交前的探索测量，单 Cycle 投影从 0.017916 升到 0.019792，单独保留，未计入五轮统计。

| Cycle 数 | 材料读取 SQL | 读取 p95 | 对账 SQL | 对账 p95 | 契约投影 SQL | 投影 p95 |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 2 → 2 | 0.0102 → 0.0098 | 8 → 7 | 0.0422 → 0.0375 | 2 → 1 | 0.0174 → 0.0163 |
| 10 | 11 → 2 | 0.0687 → 0.0514 | 17 → 7 | 0.2218 → 0.1681 | 20 → 1 | 0.2356 → 0.1523 |
| 50 | 51 → 2 | 0.2923 → 0.2431 | 57 → 7 | 0.9620 → 0.8994 | 100 → 1 | 1.6857 → 0.7522 |

50 Cycle 的投影核对局部加速约 2.24 倍，单 Cycle 的绝对变化仅约 1 微秒。旧版另有一次范围字段处理在计时区间外。测量覆盖已发布计划的读取、无需修复时的对账和无变更投影，未计入完整的发布、模型等待与端到端运行。每版每个场景共 250 次计时，低于正式门禁要求的 1,000 次，尚无端到端 100 倍加速证据。

按 inventory.py 对 f404cec9 复算，716 个生产源文件、258,177 行。本批净减 102 行，较 f1efa9d0 净增 23 行。距计划上限 129,056 行还需净减 129,121 行。测试与文档单列。无数据库迁移，未部署。按逆序撤销 f404cec9 和 0d3f5ef7 可回到第二批实现，回退前需评估重新开放旧唤醒与跨轮自动补证的风险。

## 第四批变更

- df2c50cf 修复测试顺序导致的证据过期。按原顺序先运行调度计划用例、再运行人工复验锁用例，2401ca73 与修改中的分支都曾失败。运行时模拟器把时钟与 ID 函数替换后，延迟导入的模块会一直引用旧函数。现在只替换它们在 util 模块中使用的时间和 ID 来源。生产证据时效策略未变。
- 1bdc48f2 调度器读取任务锁标识及工作流状态，持锁后重新核对。三种派发模式共用返工上限、Loop 聚合及收口流程。写事务内发现未完成步骤时可提前结束检查。仅凭兼容表无法判定完成，仍须用完整步骤视图核对只存在于 workflow_slices 的工作。保留人工审核、租约、重复提交保护、旧调度回退和影子对照。
- a1f8d48f 详情、摘要、Slice 列表和不变量审计分别在一次读取中复用工作流和步骤的等待证据。保持原信号优先级及最早等待时间。按具体 Slice ID 绑定等待状态，未等待的兄弟步骤不继承。无跨请求缓存。工作流信号判定仍有单独的查询，并发写入下不承诺所有字段来自同一数据库快照。

### 第四批验证和回退

[复跑清单](COLLABORATION.md)中运行图、进程、恢复三组一起跑，另外六组各单独运行。七份 JUnit 报告按 classname 和 name 去重，2,062 项通过。唯一未运行的是需要 ANVIL_COLLAB_EVAL_CMD 的真实模型协作评测。默认跳过的 200 Slice 隔离测试已用 ANVIL_PERF=1 单独覆盖。与 f1efa9d0 的 191 项对照逐项一致。契约脚本通过 18 组漂移检查、历史回归、628 个测试文件的分片分配校验、性能及稳定性门禁、前端类型和 903 项测试。未执行全量后端分片、真实模型任务或生产轮换。

按 inventory.py 对 a1f8d48f 复算，716 个生产源文件、258,153 行。调度改动净减 15 行，等待查询净减 9 行。累计较 f1efa9d0 净减 1 行，距离计划上限还需净减 129,097 行。测试、探针和文档不计入这一口径。

无部署或数据库迁移。要回退生产改动，先撤销 a1f8d48f，再撤销 1bdc48f2。df2c50cf 只涉及测试。当前仍扫描所有活跃工作流，待继续核对排队、变更通知和轮转补扫的原子性、重启及饥饿风险。

### 第四批调度测量

[审批等待探针](scheduler_probe.py)使用 4 个独立工作流、16 个步骤，每个工作流的首步都已提交给人工。5 轮交替顺序执行，每轮两版均新建进程和数据库，先预热 3 次，再单独跟踪一次调度连接 SQL，关闭跟踪后计时 200 次。每版共 1,000 次。表中耗时取每轮升序第 100、190、198 个样本，再分别取五轮中位数。[逐轮原始数据](scheduler-results.json)含纳秒样本与审计计数。

| 提交 | 每次调度 SQL | p50 ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|
| 2401ca73 | 1,430 | 20.29 | 21.48 | 21.84 |
| a1f8d48f | 414 | 10.12 | 10.99 | 11.54 |

两版测量前后不变量检查均通过，均保留 4 个待办、8 条等待事实和 4 个 Run，等待中没有向编排器发出唤醒请求。测量后批准其中一个工作流，下一轮恰好启动开发和测试，汇合步骤仍等待。该场景 SQL 降低 71.0%，p95 降低 48.8%。为排除维护节奏的影响，探针固定调度器单调时钟，使用隔离的测试配置与模拟编排器。该数据无法推断真实模型端到端耗时或长期负载下的吞吐。

复跑时分别从两个提交用 git archive 导出 dev，复制同一份探针到各自 dev/tests/test_scheduler_probe.py。设置 PYTHON 指向同一虚拟环境的绝对路径，每轮在两个归档根分别运行 dev/scripts/test.sh -q -s tests/test_scheduler_probe.py，奇数轮先跑旧版。

另在这两个归档的 dev 目录运行 SPEC 第 6 节 execution_baseline，预热 3 次后各测 50 次。相同摘要的合成种子含 20 个 Run、80 个步骤。两版都检测到 bench-run-0007 和 bench-run-0017 的 task_in_review_run_open 对账差异。保留这一历史样本，与上面的无异常审批场景分开报告。

| 提交及原始报告 | 调度 SQL | 调度 p95 ms | 推进阶段 p95 ms | 上下文 SQL | 组包 p95 ms | 不变量审计 SQL | 混合读 p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| [2401ca73](execution-2401ca73.json) | 1,688 | 26.73 | 14.37 | 134 | 11.03 | 328 | 4.83 |
| [a1f8d48f](execution-a1f8d48f.json) | 612 | 14.73 | 4.64 | 114 | 10.88 | 208 | 4.27 |
