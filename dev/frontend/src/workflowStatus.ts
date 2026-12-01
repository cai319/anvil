/**
 * 工作流状态词表（issue #89）。
 *
 * 后端公开 schema 只有 running/done/terminated（issue #81 移除了从未写入的
 * ``failed``）。历史 ``failed`` 行由后端读取时别名到 ``terminated``；前端仍
 * 兜底历史/未知值到 ``terminated``，避免界面出现不存在的失败态。
 */
import {
  WORKFLOW_STATUSES,
  type TaskStatus,
  type WorkflowStatus,
} from "./generated/statusVocabulary";

/** 工作流状态：由后端生成的词表派生，排除没有写入方的 ``failed``。 */
export type { WorkflowStatus };

/** 把任意输入归一化为真实存在的 workflow 状态。 */
export function normalizeWorkflowStatus(status: unknown): WorkflowStatus {
  const value = typeof status === "string" ? status.trim() : "";
  return WORKFLOW_STATUSES.includes(value as WorkflowStatus)
    ? (value as WorkflowStatus)
    : "terminated";
}

/** 工作流状态在摘要卡上的文案。 */
export function workflowStatusLabel(status: unknown, taskStatus: TaskStatus): string {
  switch (normalizeWorkflowStatus(status)) {
    case "done":
      return taskStatus === "done" ? "已完成" : "已完成 · 等待最终评审";
    case "running":
      return "推进中";
    case "terminated":
      return "已终止 · 历史执行";
  }
}
