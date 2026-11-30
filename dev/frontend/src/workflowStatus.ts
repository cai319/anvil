/**
 * 工作流状态词表（issue #89）。
 *
 * 后端 ``WorkflowOut.status`` 声明了 ``failed``，但没有任何写入方：真正表达
 * 「已终止」的只有 ``terminated``。这里把它派生为不含 ``failed`` 的 UI 类型，
 * 并把历史/未知值统一兜底到 ``terminated``，避免界面出现不存在的失败态。
 */
import type { Task, WorkflowStatus } from "./api/client";

/** 工作流状态：由后端 OpenAPI 派生，但排除没有写入方的 ``failed``。 */
export type { WorkflowStatus };

/** 把任意输入归一化为真实存在的 workflow 状态。 */
export function normalizeWorkflowStatus(status: unknown): WorkflowStatus {
  const value = typeof status === "string" ? status.trim() : "";
  if (value === "done" || value === "running" || value === "terminated") {
    return value;
  }
  return "terminated";
}

/** 工作流状态在摘要卡上的文案。 */
export function workflowStatusLabel(status: unknown, taskStatus: Task["status"]): string {
  switch (normalizeWorkflowStatus(status)) {
    case "done":
      return taskStatus === "done" ? "已完成" : "已完成 · 等待最终评审";
    case "running":
      return "推进中";
    case "terminated":
      return "已终止 · 历史执行";
  }
}
