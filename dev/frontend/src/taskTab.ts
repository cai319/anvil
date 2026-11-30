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
