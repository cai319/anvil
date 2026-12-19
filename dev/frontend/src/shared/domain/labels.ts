/**
 * Single frontend status-label/tone table (#488).
 *
 * Labels and tones are derived only from the shared vocabulary unions in
 * `vocabulary.ts`; pages, graphs and badges consume these helpers rather than
 * defining their own status maps.
 */
import type { StatusTone } from "./roleStatus";
import {
  DISPATCH_STATUSES,
  RUN_STATUSES,
  SLICE_STATUSES,
  WORKFLOW_STATUSES,
  type BlockedReason,
  type CycleStatus,
  type DispatchStatus,
  type RunStatus,
  type SliceStatus,
  type TaskStatus,
  type WorkflowStatus,
} from "./vocabulary";

export interface TaskPresentationMeta {
  label: string;
  /** 展示 tone 沿用任务状态的 CSS 类名，直接取生成词表。 */
  tone: TaskStatus;
}

export interface DisplayMeta {
  label: string;
  tone: StatusTone;
}

export const TASK_STATUS_META: Record<TaskStatus, TaskPresentationMeta> = {
  todo: { label: "待办", tone: "todo" },
  in_progress: { label: "进行中", tone: "in_progress" },
  in_review: { label: "待评审", tone: "in_review" },
  done: { label: "完成", tone: "done" },
  closed: { label: "已终止", tone: "closed" },
};

const RUN_STATUS_META: Record<RunStatus, TaskPresentationMeta> = {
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

const DISPATCH_STATUS_META_BY_STATUS: Record<DispatchStatus, TaskPresentationMeta> = {
  none: { label: "无派遣", tone: "todo" },
  open: { label: "进行中", tone: "in_progress" },
  return_ready: { label: "待回切", tone: "in_progress" },
  returning: { label: "回切中", tone: "in_progress" },
  returned: { label: "已回切", tone: "done" },
  no_return: { label: "不回切", tone: "closed" },
  cancelled: { label: "已取消", tone: "closed" },
};

export const DISPATCH_STATUS_META: Record<string, TaskPresentationMeta> =
  DISPATCH_STATUS_META_BY_STATUS;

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
  return (WORKFLOW_STATUSES as readonly string[]).includes(value)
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

/**
 * Slice (physical execution unit) labels; same vocabulary as workflow steps.
 * `sliceStatusMeta` also accepts derived aggregate values so Cycle/Loop views
 * can reuse it safely.
 */
export const SLICE_STATUS_META: Record<SliceStatus, DisplayMeta> = {
  pending: { label: "待办", tone: "gray" },
  running: { label: "进行中", tone: "orange" },
  submitted: { label: "待审核", tone: "yellow" },
  approved: { label: "完成", tone: "green" },
  rejected: { label: "已驳回", tone: "red" },
  failed: { label: "失败", tone: "red" },
  skipped: { label: "跳过", tone: "gray" },
};

export function sliceStatusMeta(status?: string | null): DisplayMeta {
  const key = typeof status === "string" ? status.trim() : "";
  return (SLICE_STATUS_META as Record<string, DisplayMeta>)[key]
    ?? { label: key || "未知", tone: "gray" };
}

export const CYCLE_STATUS_META: Record<CycleStatus, DisplayMeta> = {
  planned: { label: "待发布", tone: "gray" },
  published: { label: "已发布", tone: "green" },
  rejected: { label: "已驳回", tone: "red" },
};

export function cycleStatusMeta(status?: string | null): DisplayMeta {
  const key = typeof status === "string" ? status.trim() : "";
  return (CYCLE_STATUS_META as Record<string, DisplayMeta>)[key]
    ?? { label: key || "未知", tone: "gray" };
}

/**
 * Workflow/aggregate status meta. Persisted workflow statuses are a subset;
 * aggregate/derived view statuses (pending/ready/approved/blocked…) share the
 * same table so graph and summary views cannot diverge.
 */
export const WORKFLOW_STATUS_META: Record<string, DisplayMeta> = {
  pending: { label: "待办", tone: "gray" },
  ready: { label: "就绪", tone: "yellow" },
  running: { label: "进行中", tone: "orange" },
  submitted: { label: "待审核", tone: "yellow" },
  approved: { label: "完成", tone: "green" },
  done: { label: "完成", tone: "green" },
  skipped: { label: "跳过", tone: "gray" },
  rejected: { label: "已驳回", tone: "red" },
  failed: { label: "失败", tone: "red" },
  blocked: { label: "阻塞", tone: "red" },
  terminated: { label: "已终止", tone: "gray" },
};

/** 统一状态展示元数据；未知状态原样展示为灰色。 */
export function workflowStatusMeta(status: unknown): DisplayMeta {
  const key = typeof status === "string" ? status.trim() : "";
  return WORKFLOW_STATUS_META[key] ?? { label: key || "未知", tone: "gray" };
}

/** Derived readiness reason labels (never persisted). */
export const BLOCKED_REASON_META: Record<BlockedReason, DisplayMeta> = {
  dependency: { label: "等待依赖完成", tone: "gray" },
  failed_dependency: { label: "依赖失败", tone: "red" },
  lane_barrier: { label: "同轨道前序阻塞", tone: "red" },
  cycle_gate: { label: "迭代门禁未满足", tone: "yellow" },
  retry_backoff: { label: "等待重试退避", tone: "yellow" },
  awaiting_human: { label: "等待人工处理", tone: "yellow" },
  role_busy: { label: "角色忙碌", tone: "orange" },
  runtime_busy: { label: "运行时忙碌", tone: "orange" },
  budget: { label: "预算受限", tone: "red" },
};

export function blockedReasonLabel(reason: BlockedReason): string {
  return BLOCKED_REASON_META[reason]?.label ?? reason;
}

export function blockedReasonMeta(reason: BlockedReason): DisplayMeta {
  return BLOCKED_REASON_META[reason] ?? { label: reason, tone: "gray" };
}

export const DECISION_LABELS = {
  approve: "通过",
  reject: "打回",
  escalate: "升级人工",
  recommend_approve: "建议通过",
  recommend_reject: "建议打回",
} as const;

export const SLICE_STATUS_VOCABULARY = SLICE_STATUSES;
export const RUN_STATUS_VOCABULARY = RUN_STATUSES;

/** Knowledge completion progress copy shared by flags/cards (issue #334). */
export function completionLabel(
  completion?: { state?: string | null } | null,
): string {
  switch (completion?.state) {
    case "queued": return "补全排队中";
    case "running": return "补全处理中";
    case "completed": return "补全完成";
    case "failed": return "补全失败";
    default: return "";
  }
}
