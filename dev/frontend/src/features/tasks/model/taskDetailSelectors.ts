/**
 * 任务详情页的纯选择器：从原始数据派生模板需要的视图模型。
 *
 * 与 React 解耦，既能在 `useMemo` 里复用稳定引用，也能被 vitest 直接覆盖。
 */
import { isDoneStatus } from "../../../shared/domain/stepProgress";
import type { TaskTab } from "../../../shared/domain/taskTab";

export interface TabBadge {
  text: string;
  /** 需要醒目提示（如待确认 finding）。 */
  alert?: boolean;
}

export interface TaskTabBadgeInput {
  timelineLength: number;
  workflow: {
    steps?: readonly { status?: string | null }[];
    done_count?: number | null;
    total_count?: number | null;
  } | null;
  /** `core_count` 优先生效；旧后端缺该字段时回退 `count`。 */
  deliverables: { count: number; core_count?: number } | null;
  findingSummary: { pending: number } | null;
  childrenCount: number;
  assigneeCount: number;
}

/**
 * 任务 + 其委派/派遣子任务都属于同一协作上下文。
 * 去重并跳过空目标，保证下游 `includes` 判断不会因重复 id 抖动。
 */
export function buildRelatedTaskIds(
  taskId: string,
  delegationIds: readonly string[],
  dispatchTargetIds: readonly (string | null | undefined)[],
): string[] {
  const ids = new Set<string>([taskId]);
  for (const id of delegationIds) if (id) ids.add(id);
  for (const id of dispatchTargetIds) if (id) ids.add(id);
  return [...ids];
}

/** 决策记录按 id 建索引，供会话消息精确路由答复。 */
export function buildDecisionsById<T extends { id: string }>(
  decisions: readonly T[],
): Record<string, T> {
  const byId: Record<string, T> = {};
  for (const decision of decisions) byId[decision.id] = decision;
  return byId;
}

/** 页签徽标：与 TaskDetailHeader 原先的内联规则一一对应。 */
export function taskTabBadges(
  input: TaskTabBadgeInput,
): Partial<Record<TaskTab, TabBadge>> {
  const badges: Partial<Record<TaskTab, TabBadge>> = {};
  if (input.timelineLength > 0) {
    badges.chat = { text: String(input.timelineLength) };
  }
  if (input.workflow) {
    const steps = input.workflow.steps ?? [];
    const done = input.workflow.done_count
      ?? steps.filter((step) => isDoneStatus(step.status)).length;
    const total = input.workflow.total_count ?? steps.length;
    badges.workflow = {
      text: `${done}/${total}`,
    };
  }
  if (input.deliverables) {
    // 过程文件不应撑大页签数字：优先用核心交付件计数。
    const count = input.deliverables.core_count ?? input.deliverables.count;
    if (count > 0) badges.deliverables = { text: String(count) };
  }
  if (input.findingSummary && input.findingSummary.pending > 0) {
    badges.findings = {
      text: String(input.findingSummary.pending),
      alert: true,
    };
  }
  if (input.childrenCount > 0) {
    badges.subtasks = { text: String(input.childrenCount) };
  }
  if (input.assigneeCount > 0) {
    badges.runtime = { text: String(input.assigneeCount) };
  }
  return badges;
}
