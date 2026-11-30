/** 任务详情页签：纯解析函数，不依赖 React；由 Vitest 直接覆盖。 */
export type TaskTab =
  | "chat"
  | "workflow"
  | "deliverables"
  | "findings"
  | "subtasks"
  | "runtime";

export const TASK_TABS: readonly TaskTab[] = [
  "chat", "workflow", "deliverables", "findings", "subtasks", "runtime",
];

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
