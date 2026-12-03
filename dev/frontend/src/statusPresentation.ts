/**
 * Presentation metadata for the status vocabularies.
 *
 * Ticket #171 (contract): the status *values* live in exactly one place —
 * `generated/statusVocabulary.ts`, rendered from `anvil.status_vocab`. This
 * module only derives labels, tones and normalizers from that vocabulary; it
 * must never declare a status list of its own.
 */
import {
  DISPATCH_STATUSES,
  WORKFLOW_STATUSES,
  type DispatchStatus,
  type RunStatus,
  type TaskStatus,
  type WorkflowStatus,
} from "./generated/statusVocabulary";

interface StatusMeta {
  label: string;
  /** 展示 tone 沿用任务状态的 CSS 类名，直接取生成词表。 */
  tone: TaskStatus;
}

export const TASK_STATUS_META: Record<TaskStatus, StatusMeta> = {
  todo: { label: "待办", tone: "todo" },
  in_progress: { label: "进行中", tone: "in_progress" },
  in_review: { label: "待评审", tone: "in_review" },
  done: { label: "完成", tone: "done" },
  closed: { label: "已终止", tone: "closed" },
};

const RUN_STATUS_META: Record<RunStatus, StatusMeta> = {
  created: { label: "已创建", tone: "todo" },
  projecting: { label: "准备中", tone: "in_progress" },
  running: { label: "运行中", tone: "in_progress" },
  submitted: { label: "已提交", tone: "in_review" },
  reviewing: { label: "评审中", tone: "in_review" },
  completed: { label: "已完成", tone: "done" },
  failed: { label: "失败", tone: "closed" },
  abandoned: { label: "已放弃", tone: "closed" },
  suspended: { label: "等待唤醒", tone: "in_progress" },
};

/** 回放/时间线用的短标签（与常规语气标签区分）。 */
const RUN_STATUS_SHORT_LABEL: Record<RunStatus, string> = {
  created: "创建",
  projecting: "准备",
  running: "运行",
  submitted: "提交",
  reviewing: "评审",
  completed: "完成",
  failed: "失败",
  abandoned: "中止",
  suspended: "等待唤醒",
};

/**
 * Dispatch status labels. The key set is the generated `DispatchStatus` union,
 * so adding/removing a status in `anvil.status_vocab` makes this mapping a
 * compile error until it is updated (no second status list here).
 */
const DISPATCH_STATUS_META_BY_STATUS: Record<DispatchStatus, StatusMeta> = {
  none: { label: "无派遣", tone: "todo" },
  open: { label: "进行中", tone: "in_progress" },
  return_ready: { label: "待回切", tone: "in_progress" },
  returning: { label: "回切中", tone: "in_progress" },
  returned: { label: "已回切", tone: "done" },
  no_return: { label: "不回切", tone: "closed" },
  cancelled: { label: "已取消", tone: "closed" },
};

export const DISPATCH_STATUS_META: Record<string, StatusMeta> =
  DISPATCH_STATUS_META_BY_STATUS;

/** Test/guard helper: the generated dispatch vocabulary, not a local list. */
export function dispatchStatusVocabulary(): readonly string[] {
  return DISPATCH_STATUSES;
}

export function runStatusLabel(status: string): string {
  return RUN_STATUS_META[status as RunStatus]?.label ?? status;
}

export function runStatusShortLabel(status: string): string {
  return RUN_STATUS_SHORT_LABEL[status as RunStatus] ?? status;
}

/**
 * 工作流状态归一化（issue #89）。
 *
 * 后端公开 schema 只有 running/done/terminated（issue #81 移除了从未写入的
 * ``failed``）。历史 ``failed`` 行由后端读取时别名到 ``terminated``；前端仍
 * 兜底历史/未知值到 ``terminated``，避免界面出现不存在的失败态。
 */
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
