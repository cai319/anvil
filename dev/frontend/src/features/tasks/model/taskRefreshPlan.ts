/**
 * 任务详情刷新策略（纯函数，供 vitest 直接覆盖）。
 *
 * 背景：任务详情原先每次 tick 都会把会话/工作流/交付件/子任务/角色状态全量拉一遍，
 * 隐藏页签和终态任务也在轮询。这里把“当前页签需要哪些数据”和“轮询节奏”抽成
 * 可测试的纯逻辑，让 hook 只执行计划，不再内联判断。
 */
import type { TaskTab } from "../../../shared/domain/taskTab";
import { isTerminalTaskStatus as sharedIsTerminalTaskStatus } from "../../../shared/domain/transitions";

/** 终态任务不再产出新数据：停止轮询，只保留低频兜底与显式事件补拉。 */
export function isTerminalTaskStatus(status: string | null | undefined): boolean {
  return sharedIsTerminalTaskStatus(status);
}

export interface TaskRefreshPlan {
  /** 任务本体（页头、状态、终态判断）总是刷新。 */
  task: boolean;
  /** 会话时间线、runs、澄清、决策与草稿。 */
  chat: boolean;
  /** 工作流紧凑摘要（状态/步骤摘要/进度/等待事实；聊天页按钮也读 status）。 */
  workflow: boolean;
  /**
   * 工作流完整详情、执行历史与路径/步骤租约的按需资格（仅工作流页签）。
   * 是否真正请求由 taskWorkflowRefresh 的摘要指纹门控决定；轮询只拉摘要。
   */
  workflowDetails: boolean;
  deliverables: boolean;
  /** 父级拉取问题板 summary（问题板页签由 TaskFindingBoard 自己拉，避免重复）。 */
  findings: boolean;
  children: boolean;
  /** 任务级角色状态（getTaskRoleStates，单请求）。 */
  roleStates: boolean;
}

export interface TaskRefreshPlanInput {
  /** 当前激活的任务详情页签。 */
  tab: TaskTab;
  /**
   * 首次可见加载：一次性补齐所有页签徽标所需的数据，之后只按当前页签刷新。
   * 这样首屏行为（徽标数字）不变，而轮询成本显著下降。
   */
  bootstrap?: boolean;
  /**
   * 任务是否启用问题板；未知时按启用处理，执行阶段仍会按任务真实字段兜底。
   */
  issueBoardEnabled?: boolean;
}

export function buildTaskRefreshPlan(input: TaskRefreshPlanInput): TaskRefreshPlan {
  const { tab, bootstrap = false, issueBoardEnabled = true } = input;
  // 问题板页签挂载 TaskFindingBoard，它用 listFindings 一次性拿列表 + summary，
  // 父级再拉 getFindingSummary 就是重复请求，所以该页签下父级不拉。
  const findings = tab !== "findings" && issueBoardEnabled;

  if (bootstrap) {
    return {
      task: true,
      chat: true,
      workflow: true,
      workflowDetails: true,
      deliverables: true,
      findings,
      children: true,
      roleStates: true,
    };
  }

  const plan: TaskRefreshPlan = {
    task: true,
    chat: false,
    workflow: false,
    workflowDetails: false,
    deliverables: false,
    findings,
    children: false,
    roleStates: false,
  };

  switch (tab) {
    case "chat":
      // 会话页同时显示工作流按钮与角色侧栏，所以带上工作流本体和角色状态。
      return { ...plan, chat: true, workflow: true, roleStates: true };
    case "workflow":
      return { ...plan, workflow: true, workflowDetails: true };
    case "deliverables":
      return { ...plan, deliverables: true };
    case "subtasks":
      return { ...plan, children: true };
    case "runtime":
      // Same compact, attempt-scoped wait facts as the graph, without workflow detail.
      return { ...plan, roleStates: true, workflow: true };
    case "findings":
    default:
      return plan;
  }
}

export const ACTIVE_POLL_MS = 45_000;
export const ACTIVE_TICK_GAP_MS = 10_000;
/** 终态任务停止轮询，只保留 SSE 事件补拉。 */
export const TERMINAL_POLL_MS: number | null = null;
/** 终态任务的 tick 兜底间隔仍放宽，避免任何残留 tick 造成全量刷新。 */
export const TERMINAL_TICK_GAP_MS = 60_000;

export interface RefreshCadence {
  pollMs: number | null;
  tickMinGapMs: number;
}

/** 按任务状态决定轮询节奏：终态任务降频或停止轮询。 */
export function refreshCadence(status: string | null | undefined): RefreshCadence {
  if (isTerminalTaskStatus(status)) {
    return { pollMs: TERMINAL_POLL_MS, tickMinGapMs: TERMINAL_TICK_GAP_MS };
  }
  return { pollMs: ACTIVE_POLL_MS, tickMinGapMs: ACTIVE_TICK_GAP_MS };
}
