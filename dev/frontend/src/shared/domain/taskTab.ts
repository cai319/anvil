/** 任务详情页签：纯解析函数，不依赖 React；由 Vitest 直接覆盖。 */
export type TaskTab =
  | "chat"
  | "workflow"
  | "deliverables"
  | "findings"
  | "reviews"
  | "subtasks"
  | "runtime";

export const TASK_TABS: readonly TaskTab[] = [
  "chat", "workflow", "deliverables", "findings", "reviews", "subtasks", "runtime",
];

/** 页签元数据单一来源：头部按钮、深链解析与新页签都从这里派生。 */
export const TASK_TAB_LABELS: Record<TaskTab, string> = {
  chat: "会话",
  workflow: "工作流",
  deliverables: "交付件",
  findings: "问题板",
  reviews: "决策与复核",
  subtasks: "委派/派遣任务",
  runtime: "角色运行时",
};

/** 问题板未启用的任务不显示 findings 页签，其余页签保持注册顺序。 */
export function visibleTaskTabs(issueBoardEnabled: boolean): readonly TaskTab[] {
  return issueBoardEnabled
    ? TASK_TABS
    : TASK_TABS.filter((tab) => tab !== "findings");
}

/** `?tab=` 深链解析：未知/缺省一律回到会话页签。 */
export function parseTaskTab(raw: string | null | undefined): TaskTab {
  return (TASK_TABS as readonly string[]).includes(raw ?? "")
    ? (raw as TaskTab)
    : "chat";
}

/** 任务页签深链，供收件箱/评审抽屉跳转到指定页签。 */
export function taskTabHref(taskId: string, tab: TaskTab): string {
  return `/tasks/${encodeURIComponent(taskId)}?tab=${tab}`;
}

/** 交付件页深链：`/tasks/{id}?tab=deliverables`。 */
export function taskDeliverablesHref(taskId: string): string {
  return taskTabHref(taskId, "deliverables");
}
