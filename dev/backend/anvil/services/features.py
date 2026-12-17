"""运行时功能开关：默认值来自 config/env，用户覆盖持久化到 settings 表。

只允许修改这里登记的开关；其它配置项（端口、路径、模型窗口等）仍需环境变量
并重启。覆盖值在每次 create_app 初始化时重新应用到 config，因此重启后保留。
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from .. import config
from ..util import jdumps, now_iso
from . import ledger

_SETTING_PREFIX = "feature."
logger = logging.getLogger("anvil.features")


@dataclass(frozen=True)
class FeatureFlag:
    key: str
    attr: str
    title: str
    summary: str
    description: str
    category: str


FLAGS: tuple[FeatureFlag, ...] = (
    FeatureFlag(
        key="experience_capture",
        attr="EXPERIENCE_CAPTURE_ENABLED",
        title="自动经验捕获",
        summary="任务完成、失败、返工或评审驳回时，自动生成待审批知识草稿。",
        description=(
            "开启后：任务完成、步骤实质失败、返工或评审驳回时，自动生成 proposed 知识草稿。"
            "任务已绑定主题知识库时写入该主题库，否则写入任务级知识库的 drafts/。"
            "捕获不调用 LLM、不读取角色私有 notes，也不会自动批准。"
            "关闭后：不会自动生成草稿，只能由角色/人类显式写入或手动晋升。"
        ),
        category="knowledge",
    ),
    FeatureFlag(
        key="lesson_consolidation_enforce",
        attr="LESSON_CONSOLIDATION_ENFORCE",
        title="共享经验整合 enforce",
        summary="自动合并/替换相似经验并自动批准无歧义新卡；关闭则只审计（shadow）。",
        description=(
            "开启后：写入与每小时池任务会把相似经验自动合并/替换，质量门通过的"
            "无歧义新卡自动批准；0.60–0.85 的歧义卡进入 lesson_consolidation 例外队列，"
            "由 human 在收件箱选择「确认合并」或「保留分开」。关闭后：只写 "
            "lesson.consolidation 审计，不修改 lessons 表；新卡仍走普通审批。"
            "开关右侧显示累计自动批准数与当前待处理例外数；切换立即生效，无需重启。"
        ),
        category="knowledge",
    ),
    FeatureFlag(
        key="knowledge_harvest_reminder",
        attr="KNOWLEDGE_HARVEST_REMINDER_ENABLED",
        title="任务完成知识收割提醒",
        summary="任务 done 后自动提醒 Cindy 收割任务/主题/频道知识。",
        description=(
            "开启后：Cindy 规划完成且 human 落板 workflow 时自动生成一条 when(task done) 提醒，"
            "任务完成时触发 Cindy 用任务上下文整理任务知识、主题知识与频道知识；Cindy 只写 "
            "proposed/待审草稿，不自动批准，人工/任务参与者批准后生效。取消/删除任务会移除"
            "未触发提醒，重新打开已落板任务会补回。关闭后：不再自动生成提醒，已有提醒保留；"
            "仍可手工创建 when 提醒。"
        ),
        category="knowledge",
    ),
    FeatureFlag(
        key="knowledge_llm_cleaning",
        attr="KNOWLEDGE_LLM_CLEANING_ENABLED",
        title="LLM 知识清洗",
        summary="人工按需把 proposed 知识卡整理成“场景/效果/证据”结构。",
        description=(
            "开启后：可在主题知识库审批页对单张 proposed 卡执行“LLM 清洗预览”，"
            "查看字段/正文 diff 和引用后再决定是否应用；也可用 CLI 小批量 dry-run。"
            "清洗只写回 proposed，不自动批准，不编造证据，失败时保留原卡。"
            "关闭后：隐藏清洗入口，API 返回 409；质量门仍生效。"
        ),
        category="knowledge",
    ),
    FeatureFlag(
        key="knowledge_repos",
        attr="KNOWLEDGE_REPOS_ENABLED",
        title="主题知识库自动绑定",
        summary="建任务时自动识别并绑定主题知识库；低相关时创建任务级知识库。",
        description=(
            "开启后：创建任务时按标题、描述和标签自动识别并绑定最多 3 个主题知识库；"
            "相关性低于阈值且有主题信号时，在任务工作空间内创建任务级知识库。"
            "关闭后：不自动绑定或创建，已有绑定保留，新任务回退到 shared/legacy 检索范围。"
        ),
        category="knowledge",
    ),
    FeatureFlag(
        key="task_knowledge",
        attr="TASK_KNOWLEDGE_ENABLED",
        title="任务知识注入",
        summary="把当前任务的任务共享知识注入角色上下文。",
        description=(
            "开启后：当前任务的任务共享知识会进入 CIC / one-shot 上下文，任务参与角色可读写。"
            "关闭后：已有任务知识保留，但不再注入新上下文；写入与审批数据不受影响。"
        ),
        category="knowledge",
    ),
    FeatureFlag(
        key="channel_knowledge",
        attr="CHANNEL_KNOWLEDGE_ENABLED",
        title="频道知识注入",
        summary="让绑定频道的任务在上下文与规划阶段读取频道知识。",
        description=(
            "开启后：绑定频道的任务在 CIC 和规划阶段会读取该频道已批准的频道知识。"
            "关闭后：频道知识仍可创建、审批和存储，但不会进入任务上下文。"
        ),
        category="knowledge",
    ),
    FeatureFlag(
        key="context_manifest",
        attr="CONTEXT_MANIFEST_ENABLED",
        title="上下文来源清单",
        summary="记录每次上下文注入了哪些知识、来源和字符数。",
        description=(
            "开启后：每次 CIC 和运行时投影都会记录上下文块（层级、来源 ID、字符数、"
            "是否注入、丢弃原因），用于回答“为什么这条知识进入了上下文”以及审计跨任务污染。"
            "关闭后：不写清单，少量减少数据库写入，但失去上下文可观测性。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="planning_v2",
        attr="PLANNING_V2",
        title="规划链路 v2",
        summary="Cindy 使用模板化协议、单次上下文包、loop v2 与运行时切片。",
        description=(
            "开启后：Cindy 使用外置 Markdown 模板、冷/热唤醒上下文包、loop kind/硬上限、"
            "plan_shape flat/loop/auto 与 plan_slices 运行时 cycles。关闭后：上下文装配与"
            "澄清轮次回退到旧路径；提示词已外置为模板，完整回退到 v1.65 仍需版本回滚。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="deferred_projection",
        attr="DEFERRED_PROJECTION",
        title="延迟投影",
        summary="持久会话在实际投递前才写 CLAUDE.md，避免任务间互相覆盖。",
        description=(
            "开启后：持久会话在实际投递前才写 CLAUDE.md / .claude，避免任务 B 的投影"
            "覆盖正在执行的任务 A。关闭后：回到 run 创建时投影，任务并行时可能出现跨任务"
            "文件覆盖，不建议关闭。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="projection_stable_only",
        attr="PROJECTION_STABLE_ONLY",
        title="冻结 L0 指令前缀",
        summary="指令文件只保留会话内稳定的 L0 前缀，易变知识改由消息投递。",
        description=(
            "开启后：工作区指令文件（CLAUDE.md/AGENTS.md）的 managed block 只写入系统提示、"
            "职责、instruction、工作流与角色准则等会话内稳定内容；任务/频道/主题知识、"
            "笔记、共享经验与任务正文改为通过 Context Packet 与唤醒增量投递，保证 prompt "
            "cache 前缀字节稳定。无任务后台 Run 不再把整段 prompt 抄进指令文件。"
            "关闭后：恢复旧的完整投影。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="task_workspace",
        attr="TASK_WORKSPACE_ENABLED",
        title="任务独立工作空间",
        summary="每个任务使用独立目录，隔离代码、产物和任务级知识草稿。",
        description=(
            "开启后：每个任务使用独立 data/task-workspaces/<task-id>/，代码、产物和任务级"
            "知识草稿互不串扰。关闭后：回退角色 home，多个任务共享目录和投影文件。"
            "仅影响后续新任务/新 run，已有工作空间不会删除。"
        ),
        category="workspace",
    ),
    FeatureFlag(
        key="task_workspace_cleanup",
        attr="TASK_WORKSPACE_CLEANUP_ENABLED",
        title="工作空间自动清理",
        summary="按保留天数清理已归档任务的工作空间，活跃任务永不清理。",
        description=(
            "开启后：调度器按 ANVIL_TASK_WORKSPACE_RETENTION_DAYS（默认 30 天）清理"
            "已归档任务的工作空间；active 任务永不清理。关闭后：不自动删除，磁盘占用会"
            "持续增长，需要人工清理。"
        ),
        category="workspace",
    ),
    FeatureFlag(
        key="dispatch_auto_from_mention",
        attr="DISPATCH_AUTO_FROM_MENTION",
        title="Agent 间 @ 自动派遣",
        summary="Agent 间 @ 判定为独立工作时自动创建派遣子任务；关闭则退回当前 task 回复 run。",
        description=(
            "人类 @ 和显式 context_mode=dispatch 始终可派遣；此开关只控制 Agent 之间的"
            "自动升级。开启后：Agent 对无关请求的 @ 会创建不阻塞当前 workflow 的派遣"
            "子任务（独立 task 上下文，完成后可自动回切）。关闭后：不创建 child task，"
            "也不新建 slice；改为在当前 task 的已有 slice 或任务级上下文创建/复用一个"
            " @ 回复 run。关闭不停止执行，只是不独立建卡；适合先观察 router 判断，再"
            "决定是否开启自动派遣。派遣/委派都是子任务：不修改 workflow、不需要 Cindy "
            "介入；派遣提交即完成（无人工评审），委派由派发角色验收并释放父步骤；"
            "父 workflow 的最终人工审批不受影响。"
        ),
        category="collaboration",
    ),
    FeatureFlag(
        key="dispatch_circuit_breaker",
        attr="DISPATCH_CIRCUIT_BREAKER",
        title="派遣失败熔断（影子）",
        summary="按失败历史给出允许/退避/熔断/配额暂停决策；默认只审计不改调度。",
        description=(
            "开启（默认关闭=影子）：调度 tick 与人工认领共用同一个派遣决策面，"
            "根据 (task, role) 的连续瞬态失败、runtime 级配额/限流证据给出 allow / "
            "backoff / circuit_open / paused_by_quota。关闭时决策只写审计并在治理"
            "状态接口暴露，不改变任何派遣或认领行为；开启后才按决策阻止新的唤醒。"
            "成功 run、配额冷却结束或人工 resume 会清除对应熔断。"
        ),
        category="collaboration",
    ),
    FeatureFlag(
        key="role_rsi",
        attr="ROLE_RSI_ENABLED",
        title="角色 RSI（总开关）",
        summary="角色 RSI 总开关：从任务中复盘、积累经验并产生演进候选。",
        description=(
            "开启后：任务完成写回执；满足条件时在角色空闲窗口反思，产出经验卡、候选和"
            "运行时提案；所有晋级仍需人工。关闭后：不产生观测/候选，现有行为不变。"
            "建议先按角色 definition.rsi.enabled 试点。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_autonomous_knowledge",
        attr="ROLE_RSI_AUTONOMOUS_KNOWLEDGE",
        title="RSI 自主知识卡",
        summary="允许 RSI 把成功任务的经验直接写成角色私有经验卡。",
        description=(
            "开启后：成功任务提炼的经验卡可自主写入，仍受质量、去重和实践门控制；"
            "失败/返工只写 draft。关闭后：所有知识卡都要人工批准。"
            "不改系统提示、工具或权限。v1.85.1 起默认关闭：检索知识必须通过"
            "不可信数据边界（作用域过滤、不覆盖 Charter、不授予工具权限、"
            "提示注入拒绝）后才允许开启。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_reflection",
        attr="ROLE_RSI_REFLECTION",
        title="RSI 反思 run",
        summary="让角色在空闲窗口复盘近期任务，生成候选与经验。",
        description=(
            "开启后：满足触发条件时创建一次性反思 run，消耗角色 runtime token；"
            "任务唤醒会抢占。关闭后：只积累 observation，不调用模型。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_evaluation",
        attr="ROLE_RSI_EVALUATION",
        title="RSI 自动评估准入（v1.85 起强制）",
        summary="候选先跑隐藏回放对比；只有冻结的晋级 suite 的 promote 才进入人工评审。",
        description=(
            "v1.85 起评估 worker 随 RSI 总开关启动：候选创建后自动入队做隐藏回放对比。"
            "8+8 只作为启动冒烟门，不能作为晋级证据；正式晋级需要显式标记为 promotion、"
            "覆盖 success/failure/rework/handoff/negative_transfer 家族、"
            "声明主指标（首次验收通过率或人工返工率）与护栏、并已冻结出 digest 的 suite。"
            "没有合格 suite 时产品保持 shadow-only，候选不会进入生产试点。"
            "只有合格 suite 的 promote 结论才进入 HumanTodo；reject 自动归档，"
            "inconclusive 不进入人工评审。"
            "该开关保留用于旧配置兼容，不再是自动评估的前置条件。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_eval_baseline_cache",
        attr="ROLE_RSI_EVAL_BASELINE_CACHE",
        title="RSI 评估 baseline 重放缓存",
        summary="同一 baseline 套件在多个候选间只重放一次；候选重放永不缓存。",
        description=(
            "开启（默认）：评估器按 suite digest、baseline version、item digest、"
            "eval config digest 与 baseline working set hash 缓存 baseline 重放结果。"
            "相同 key 的后续候选直接复用，任一 digest 变化即失效；候选回放始终重新执行，"
            "不会写入缓存。缓存只复用 baseline 评分/费用数据，不改变评估结论；"
            "eval 用量仍只记在 eval_runs.cost_json，不写入 token_usage。"
            "关闭：每次候选评估都重新重放 baseline，回到 v1.86 行为，仅用于回滚排障。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_evaluation_ui",
        attr="ROLE_EVALUATION_UI",
        title="角色执行评分（只读 UI）",
        summary="任务详情展示各角色系统执行评分，角色页展示聚合与趋势；不做排行榜。",
        description=(
            "开启后：done/closed 任务详情页显示只读的「执行评分」卡片，按角色展示"
            "系统分、置信度、policy kind、可展开的 breakdown 与证据链接；证据不足的"
            "角色显示 insufficient_evidence，不显示 0 分。角色页展示该角色的聚合"
            "（n、均值、中位数、分布、样本不足/低置信数量、按 policy_kind 分组、"
            "人工校准汇总），样本少于 5 时标注“样本不足”且不展示趋势，不做跨角色"
            "排名或对比。只读，不提供人工校准入口，也不改变评审/任务状态。"
            "关闭后：卡片、评分面板和评分请求都不出现，页面行为不变；"
            "已有评分记录仍可通过只读 API 读取。"
            "与 ANVIL_ROLE_EVALUATION（计算开关）相互独立：关闭计算不会删除历史评分。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_evaluation_human",
        attr="ROLE_EVALUATION_HUMAN",
        title="角色执行评分（人工校准）",
        summary="done 任务详情提供可选的人工采纳/调整/跳过，不覆盖系统分与任务状态。",
        description=(
            "开启且「角色执行评分（只读 UI）」同时开启时：done 任务详情的执行评分卡片"
            "提供一次可选人工校准——采纳系统分、调整为 1–5 分（可附 2000 字内评论）"
            "或跳过。人工结果写入独立 annotation，不覆盖系统分、不创建收件箱待办、"
            "不进入评审、不改变任务状态；跳过后不再提示；closed 任务不展示校准入口。"
            "关闭后：只读评分卡片不受影响，annotation 端点返回 404。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_evaluation_rsi_evidence",
        attr="ROLE_EVALUATION_RSI_EVIDENCE",
        title="角色执行评分（RSI 证据）",
        summary="把脱敏的执行评价聚合接入 RSI evidence 与 rsi show；默认关闭。",
        description=(
            "开启且 RSI 总开关开启时：rsi_episodes.build_evidence 与 rsi show / "
            "status 增加只读 evaluations 块，包含系统分聚合（n、均值、中位数、"
            "分布、证据不足数、按 policy_kind 分组）、人工校准汇总（采纳率、"
            "平均偏差）以及最近任务的 policy_kind / 分数 / 置信度。逐任务人工"
            "评论、评分人身份与原始 annotation 文本永不进入证据。评分不进入 "
            "soak_check、promote/reject、自动回滚或任务 readiness；关闭后不再"
            "输出该块，历史评分仍可只读读取。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_auto_rollback",
        attr="ROLE_RSI_AUTO_ROLLBACK",
        title="RSI SOAKING 自动回滚",
        summary="晋级后观察窗内表现变差时，自动回到上一批准版本。",
        description=(
            "开启后：新版本晋级后持续看实际成功率和返工，连续退化超过噪声阈值就切回"
            "上一个曾人工批准的版本，并写审计。只回到人工批准过的状态，不会自动晋级；"
            "关闭后只告警，由人工回滚。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_rubric_judge",
        attr="ROLE_RSI_RUBRIC_JUDGE",
        title="RSI rubric judge",
        summary="没有确定性验收时，用固定评分器给出诊断。",
        description=(
            "开启后：可用冻结 rubric judge 产出诊断，但需要人工校准（κ≥0.6）和抽检；"
            "结论仍封顶 inconclusive，不能单独作为晋级依据。默认关闭；"
            "优先使用确定性 verifier。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_lock_strategy",
        attr="ROLE_RSI_LOCK_STRATEGY",
        title="锁定 Strategy 直写",
        summary="agent 不能直接改 instruction/principles，只能提候选。",
        description=(
            "开启后：agent 直写 instruction 会被拒绝；追加准则会转成待审批候选；"
            "human 直写仍可用。正式启用 RSI 的角色建议开启，避免绕过反思与评估。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_strategy_publishing",
        attr="ROLE_RSI_STRATEGY_PUBLISHING",
        title="Strategy 发布",
        summary="允许把 Strategy 候选/直写发布到生产；默认关闭。",
        description=(
            "关闭（默认）：Strategy 候选（principles、instruction.strategy、"
            "playbook 编辑）与直接写 instruction/principles 在应用或发布入口被拒绝，"
            "并写审计，角色内容不变；知识卡演进仍照常可用。"
            "开启后：通过评估的 Strategy 候选与人工直写可以发布到角色内容。"
            "该开关只控制 Strategy，不影响知识卡。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="role_rsi_replay_l2",
        attr="ROLE_RSI_REPLAY_L2",
        title="RSI 任务回放 L2",
        summary="预留开关：在隔离环境重跑历史任务。",
        description=(
            "设计上用于让候选在临时角色 home/workspace 中执行真实任务；"
            "当前版本的 ReplayRunner 由“RSI 隐藏回放评估”控制，本开关尚未单独生效，"
            "保留给后续拆分 L1/L2 门控。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="runtime_proposals",
        attr="RUNTIME_PROPOSALS_ENABLED",
        title="运行时改进提案",
        summary="把角色遇到的运行时问题整理成给人类执行的修复提案。",
        description=(
            "角色遇到 skill 加载失败、MCP 连不上、runtime 配置/超时等自己不能改的问题时，"
            "生成带证据和修复建议的 Markdown 提案。默认开启：只生成提案，不会自动应用；"
            "角色只能建 draft/追加证据，流转和导出由 human 完成。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="runtime_proposal_detector",
        attr="RUNTIME_PROPOSAL_DETECTOR",
        title="运行时提案自动检测",
        summary="系统巡检员：扫描运行时健康和失败 run，自动创建 draft。",
        description=(
            "定期检查 runtime 是否 missing/unhealthy，以及超时/启动失败/上下文溢出的 run，"
            "自动创建 draft 并附证据。不会改运行时、审批或推进生命周期。"
            "默认关闭：运行时不稳定时可能一次生成很多 draft；当前只覆盖这几类信号，"
            "其他问题仍靠角色/人工提案。"
        ),
        category="evolution",
    ),
    FeatureFlag(
        key="cindy_clarification",
        attr="CINDY_CLARIFICATION_ENABLED",
        title="Cindy 规划前澄清",
        summary="Cindy 首次规划任务前先澄清意图、确认任务简报与流程强度。",
        description=(
            "开启后：Cindy 在首次规划阶段先进入澄清对话（每轮 1-3 个带推荐答案的问题），"
            "产出结构化任务简报；human 在任务会话的简报卡确认或跳过后，才允许创建 workflow "
            "草案并启动 planner。流程强度在澄清阶段选择，未确认简报时服务端拒绝 workflow 草案。"
            "只影响 Cindy 的首次规划阶段；已有 workflow、已执行、非 todo 任务完全不受影响。"
            "关闭后：Cindy 回到直接规划，已有澄清状态不影响已启动的 run。"
        ),
        category="workflow",
    ),
    FeatureFlag(
        key="acceptance_step",
        attr="ACCEPTANCE_STEP_ENABLED",
        title="显式验收步骤（model A）",
        summary="终止 decision 步骤声明 accepts_task；人工批准即任务验收，直接 done。",
        description=(
            "开启后：工作流定义可在终止静态 decision 步骤（kind=decision，"
            "authority=human|joint）声明 accepts_task。人工批准该步骤前先做与任务"
            "终审相同的就绪检查（问题板就绪：完成或空板无 reviewer 自动放行，"
            "gating findings 已决、无未完成子任务、"
            "无其他 running workflow）；就绪则任务直接 done，驳回仍走 on_reject "
            "返工，joint 下 AI 只记录建议。关闭后：批准 decision 步骤仍按旧路径"
            "进入任务级最终评审；已通过验收的任务保持 done（有审计）。"
        ),
        category="workflow",
    ),
    FeatureFlag(
        key="restart_recovery_recurring",
        attr="RESTART_RECOVERY_RECURRING",
        title="重启恢复每 tick 重试（v1.70）",
        summary="后端重启后被跳过的 run 在后续 tick 继续恢复；关闭回到一次性启动恢复。",
        description=(
            "开启（默认）：重启恢复是每 tick 的常规阶段，角色忙/退避未到/pump 瞬态失败"
            "而跳过的 run 会在后续 tick 继续尝试，并保留每角色串行、3 次上限与指数退避。"
            "关闭：回到 v1.69 的一次性启动恢复（成功恢复一个 run 后本进程不再重试），"
            "仅用于回滚排障；被跳过的 run 可能永久停在 suspended。"
        ),
        category="rollback",
    ),
    FeatureFlag(
        key="strict_state_cas",
        attr="STRICT_STATE_CAS",
        title="严格状态 CAS（v1.70）",
        summary="run/task 状态迁移必须命中允许的来源状态；关闭回到旧的无守卫写入。",
        description=(
            "开启（默认）：所有带 from_statuses 的状态迁移做 compare-and-set，"
            "终态不可被并发覆盖/复活。关闭：忽略 from_statuses 直接写目标状态，"
            "回到 v1.69 行为，仅用于回滚排障，会重新引入取消/完成被覆盖的风险。"
        ),
        category="rollback",
    ),
    FeatureFlag(
        key="sse_event_driven",
        attr="SSE_EVENT_DRIVEN",
        title="SSE 事件驱动（v1.70）",
        summary="有界队列、按状态变化发布；关闭回到每 5 秒无条件广播。",
        description=(
            "开启（默认）：每个订阅有界队列，tick 合并、仅状态变化时发布，空闲只发"
            "keep-alive；慢客户端不会导致内存增长。关闭：回到 v1.69 的无界队列与"
            "每 5 秒无条件 tick 广播，仅用于回滚排障。"
        ),
        category="rollback",
    ),
    FeatureFlag(
        key="db_pool",
        attr="DB_POOL_ENABLED",
        title="SQLite 连接池（v1.87.5）",
        summary="请求连接默认复用进程级有界连接池；关闭回滚为逐连接直开。",
        description=(
            "开启（默认）：请求连接经进程级有界连接池租约复用，默认 8 连接、"
            "2 MiB 页缓存、无 mmap，降低并发读的 RSS 放大。关闭：回滚到每个请求"
            "新建/关闭 SQLite 连接（ANVIL_DB_POOL=0 等价），仅用于排障。"
        ),
        category="rollback",
    ),
    FeatureFlag(
        key="history_retention",
        attr="HISTORY_RETENTION_ENABLED",
        title="历史保留与孤儿清理（v1.87.5）",
        summary="按保留期清理过期历史、终态队列表/后台作业与孤儿文件。",
        description=(
            "开启（默认）：启动时执行一次幂等孤儿清理，调度维护 phase 按保留期"
            "清理 events/audit/leases/检索事件、终态 run_deliveries 与"
            "background_jobs、终态 checkpoints 及过期/孤立文件；ADR-0020 "
            "经验整合审计/回滚数据和活跃任务事实永远豁免。关闭：不执行自动"
            "清理与启动孤儿清理（ANVIL_HISTORY_RETENTION=0 等价），仅用于回滚。"
        ),
        category="rollback",
    ),
    FeatureFlag(
        key="history_retention_vacuum",
        attr="HISTORY_RETENTION_VACUUM_ENABLED",
        title="历史清理后空间整理（v1.87.5）",
        summary="清理后执行 SQLite 增量 VACUUM 回收空闲页；关闭只删除不整理。",
        description=(
            "开启（默认）：历史保留删除数据后执行 incremental_vacuum/VACUUM 回收"
            "磁盘空间。关闭（ANVIL_HISTORY_RETENTION_VACUUM=0 等价）：只删除行，"
            "不执行 VACUUM，用于排障或规避长写锁。"
        ),
        category="rollback",
    ),
    FeatureFlag(
        key="history_retention_analyze",
        attr="HISTORY_RETENTION_ANALYZE_ENABLED",
        title="历史清理后统计信息更新（v1.87.5）",
        summary="清理后执行 ANALYZE/PRAGMA optimize 更新查询计划统计。",
        description=(
            "开启（默认）：历史保留删除数据后对相关表执行 ANALYZE 与 "
            "PRAGMA optimize，避免删除后查询计划退化。关闭"
            "（ANVIL_HISTORY_RETENTION_ANALYZE=0 等价）：跳过统计更新，"
            "仅用于回滚/排障。"
        ),
        category="rollback",
    ),
    FeatureFlag(
        key="sandbox",
        attr="SANDBOX_ENABLED",
        title="执行沙箱",
        summary="角色执行与 PoC 运行使用 OS 级沙箱边界。",
        description=(
            "开启后：角色进程经平台沙箱启动（macOS Seatbelt / Windows 命名 Job），"
            "工作区写范围、资源上限与 Anvil 秘密读拒绝生效；严格档缺失时阻止 PoC/动态验证。"
            "关闭后：退回宿主直跑（等同 host-unsafe），安全边界消失；仅用于排障。"
            "环境变量 ANVIL_SANDBOX=host-unsafe 优先于本开关。"
        ),
        category="security",
    ),
    FeatureFlag(
        key="daily_review_activity_gate",
        attr="DAILY_REVIEW_ACTIVITY_GATE",
        title="每日复盘活动门控（v1.87）",
        summary="角色最近 lookback 内无 Run/活动/笔记时跳过当次每日复盘。",
        description=(
            "开启（默认）：每日复盘 reminder 仍为所有启用角色创建；触发时若角色在"
            "最近 24 小时（ANVIL_DAILY_REVIEW_ACTIVITY_LOOKBACK_HOURS 可调）内没有"
            "任何 Run、活动或笔记，则跳过本次唤醒，只推进 next_fire_at 并写 "
            "reminder.daily_review_skipped 审计。自动复盘自身的 Run 不算活动；"
            "用户自定义 prompt 的 reminder 不受门控。关闭：恢复每天固定触发。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="daily_review",
        attr="DAILY_REVIEW_ENABLED",
        title="自动每日复盘（v1.87）",
        summary="为所有启用角色自动创建并触发每日复盘 reminder。",
        description=(
            "开启（默认）：新建/回填角色时自动维护一条每日 09:00 复盘 reminder，"
            "并在到期时创建唤醒。关闭：不再自动创建复盘 reminder；已存在的自动复盘"
            " reminder 到期时只推进下次触发时间、不创建 Run，并写跳过审计。"
            "用于整体回滚自动复盘。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="aux_fresh_context",
        attr="AUX_FRESH_CONTEXT",
        title="后台 Run 独立 aux 上下文（v1.87）",
        summary="每日复盘、提醒、lesson/note 补齐等无任务 Run 各自使用 aux:<run_id> 短会话。",
        description=(
            "开启（默认）：无任务 aux Run 分配独立的 __global__::stage::aux:<run_id> "
            "上下文槽，不再续跑共享的 __global__ 长会话；每次分配写 "
            "context.aux_slot_allocated 审计。关闭：aux 调用方回退到旧 __global__ 槽，"
            "行为与 v1.86 一致。RSI 反思使用自己的 __rsi_reflect__ 槽，不受此开关影响。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="jit_memory_tiers",
        attr="JIT_MEMORY_TIERS",
        title="JIT 知识检索 + 记忆分层（v1.87）",
        summary="notes/lessons/频道/任务/主题知识改为 L0–L3 分层与 top-k 指针注入。",
        description=(
            "开启：L0 常驻合同永不裁剪；L1 每次唤醒工作集（前次摘要、未读、"
            "决策/阻塞、top-3 笔记）≤2K token；L2 每个来源只给 top-3 条、每条 "
            "≤300 token，并附文件/检索命令指针；L3 归档（完整日志/动作）只给指针，"
            "绝不批量注入。零相关命中时只保留知识索引与搜索命令。Context Manifest "
            "记录每个区块的 tier、来源与字符数。关闭（默认）：恢复 v1.86 的批量注入，"
            "用于一键回滚；预算可用 ANVIL_MEMORY_L1_TOKEN_BUDGET、"
            "ANVIL_MEMORY_L2_MAX_ITEMS、ANVIL_MEMORY_L2_ITEM_TOKEN_BUDGET 调整。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="loop_carry_summary",
        attr="LOOP_CARRY_SUMMARY",
        title="Loop 摘要接力（v1.87）",
        summary="跨 Cycle 只交接上一 Cycle 同一 Logical Step 的 ≤500 token 摘要与证据指针。",
        description=(
            "开启：每个物理 Slice 仍使用独立的 Native Session，跨 Cycle 不共享完整"
            "会话；下一 Cycle 的冷 CIC 只注入上一 Cycle 同一 Logical Step 的摘要、"
            "上一 Slice/run 与证据指针，最多 500 token，避免每个 Cycle 重新冷启动，"
            "又避免整段会话平方增长。嵌套 Loop 按 canonical loop_item_id/cycle_id "
            "解析，不会借用其它 Loop 的 Cycle。关闭（默认）：恢复 v1.86 的纯冷启动。"
            "预算可用 ANVIL_LOOP_CARRY_SUMMARY_MAX_TOKENS 调整。"
        ),
        category="context",
    ),
    FeatureFlag(
        key="recitation",
        attr="RECITATION_ENABLED",
        title="唤醒进度便签（v1.87）",
        summary="每次唤醒在上下文末尾注入 5 行进度便签（目标/已完成/下一步/阻塞/文件）。",
        description=(
            "开启：冷唤醒与热唤醒增量末尾都会注入 5 行进度便签，内容由任务/工作流"
            "持久状态确定性重建，并写入 notes 存储（kind=recitation），因此轮换或"
            "换会话后仍可恢复，不必重新探索。便签不计入知识检索，不会重复注入。"
            "关闭（默认）：唤醒布局与 v1.86 一致，用于一键回滚；可用环境变量 "
            "ANVIL_RECITATION=1/0 设置默认值。"
        ),
        category="context",
    ),
)

_BY_KEY = {flag.key: flag for flag in FLAGS}
# 进程启动时的默认值（来自环境变量/config）；用户覆盖在 DB settings 中。
_BASE_VALUES = {flag.attr: bool(getattr(config, flag.attr)) for flag in FLAGS}


def _bool(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _setting_key(flag: FeatureFlag) -> str:
    return f"{_SETTING_PREFIX}{flag.key}"


_LESSON_MODE_KEY = "lesson_consolidation_enforce"


def _sync_lesson_mode(enabled: bool | None = None) -> None:
    """Keep the env-style mode string in step with the boolean UI flag."""
    if _LESSON_MODE_KEY not in _BY_KEY:
        return
    value = (bool(getattr(config, "LESSON_CONSOLIDATION_ENFORCE"))
             if enabled is None else enabled)
    config.LESSON_CONSOLIDATION_MODE = "enforce" if value else "shadow"


def _stored_values(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT key, value FROM settings WHERE key LIKE ?",
        (f"{_SETTING_PREFIX}%",)).fetchall()
    return {str(row["key"])[len(_SETTING_PREFIX):]: str(row["value"]) for row in rows}


def _flag_payload(flag: FeatureFlag, *, value: bool, overridden: bool,
                  meta: dict | None = None) -> dict:
    return {
        "key": flag.key,
        "title": flag.title,
        "summary": flag.summary,
        "description": flag.description,
        "category": flag.category,
        "config_attr": flag.attr,
        "value": value,
        "default": _BASE_VALUES[flag.attr],
        "overridden": overridden,
        "meta": dict(meta or {}),
    }


def _flag_meta(conn: sqlite3.Connection, flag: FeatureFlag) -> dict:
    """Small read-only counters shown next to a flag in the tooling page."""
    if flag.key == _LESSON_MODE_KEY:
        try:
            from . import lesson_consolidation
            return lesson_consolidation.consolidation_stats(conn)
        except Exception:  # noqa: BLE001 —— 计数失败不能阻断开关页
            logger.exception("failed to read lesson consolidation stats")
    return {}


def list_flags(conn: sqlite3.Connection) -> list[dict]:
    stored = _stored_values(conn)
    result = []
    for flag in FLAGS:
        overridden = flag.key in stored
        value = _bool(stored[flag.key]) if overridden else bool(getattr(config, flag.attr))
        result.append(_flag_payload(
            flag, value=value, overridden=overridden,
            meta=_flag_meta(conn, flag)))
    return result


def set_flag(conn: sqlite3.Connection, key: str, value: object, *,
             actor: str = "human") -> dict:
    flag = _BY_KEY.get(key)
    if flag is None:
        raise LookupError(key)
    enabled = _bool(value)
    previous = bool(getattr(config, flag.attr))
    default = _BASE_VALUES[flag.attr]
    setattr(config, flag.attr, enabled)
    _sync_lesson_mode()
    now = now_iso()
    # 切换回默认值等价于恢复默认：删除持久化覆盖，避免“值已回默认但
    # overridden 仍为 true”的隐性状态。
    restored_default = enabled == default
    if restored_default:
        conn.execute("DELETE FROM settings WHERE key=?", (_setting_key(flag),))
    else:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (_setting_key(flag), "1" if enabled else "0", now))
    ledger.emit_audit(
        conn, role_slug=actor,
        task_id=None,
        action="feature.toggle",
        payload=jdumps({
            "key": key, "value": enabled, "previous": previous,
            "restored_default": restored_default,
        }),
        now=now)
    # #293: enabling the rollout installs the built-in audit template right
    # away; disabling leaves it installed but runtime-inert (get_workflow,
    # human_wait and the planner all gate on the flag).
    if enabled and key == "acceptance_step":
        try:
            from . import templates as template_service
            template_service.ensure_builtin_templates(conn, enabled=True)
        except Exception:  # noqa: BLE001 —— 模板安装失败不阻断开关切换
            logger.exception("failed to install built-in acceptance template")
    conn.commit()
    logger.info(
        "feature toggle actor=%s key=%s previous=%s value=%s restored_default=%s",
        actor, key, previous, enabled, restored_default)
    return _flag_payload(flag, value=enabled,
                         overridden=not restored_default,
                         meta=_flag_meta(conn, flag))


def reset_flag(conn: sqlite3.Connection, key: str, *,
               actor: str = "human") -> dict:
    flag = _BY_KEY.get(key)
    if flag is None:
        raise LookupError(key)
    default = _BASE_VALUES[flag.attr]
    conn.execute("DELETE FROM settings WHERE key=?", (_setting_key(flag),))
    setattr(config, flag.attr, default)
    _sync_lesson_mode()
    ledger.emit_audit(
        conn, role_slug=actor,
        task_id=None,
        action="feature.reset",
        payload=jdumps({"key": key, "value": default}),
        now=now_iso())
    conn.commit()
    logger.info("feature reset actor=%s key=%s value=%s", actor, key, default)
    return _flag_payload(flag, value=default, overridden=False,
                         meta=_flag_meta(conn, flag))


def apply_overrides(conn: sqlite3.Connection) -> None:
    """启动时把持久化覆盖应用到 config；没有覆盖的开关恢复 env 默认值。"""
    stored = _stored_values(conn)
    for flag in FLAGS:
        if flag.key in stored:
            setattr(config, flag.attr, _bool(stored[flag.key]))
        else:
            setattr(config, flag.attr, _BASE_VALUES[flag.attr])
    _sync_lesson_mode()


def reset_runtime() -> None:
    """测试/维护用：把当前进程的开关恢复到启动默认值（不写 DB）。"""
    for flag in FLAGS:
        setattr(config, flag.attr, _BASE_VALUES[flag.attr])
    _sync_lesson_mode()
