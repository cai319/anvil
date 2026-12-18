/**
 * 任务大厅看板的纯视图模型。
 *
 * 这里只做数据 → 展示决策，不依赖 React/DOM，便于在 node Vitest 中覆盖。
 * HITL 派生语义复用 `awaitingHuman.ts`，避免任务卡按所在列误判审核动作。
 */
import type { TaskRoleStatusSummary } from "../../api/tasks";
import {
  awaitingHumanActionHref,
  awaitingHumanBadge,
  isDerivedWaiting,
  showsTaskReviewActions,
  TASK_REVIEW_BADGE,
} from "../../model/awaitingHuman";
import { TASK_STATUSES, type TaskStatus } from "../../../../generated/statusVocabulary";
import { isDoneStatus } from "../../../../shared/domain/stepProgress";
import { isFailedSliceStatus } from "../../../../shared/domain/transitions";
import { parseTime } from "../../../../shared/ui/time";

/** 卡片渲染需要的最小任务结构；Task 可直接赋给它。 */
export interface LobbyTaskLike {
  id: string;
  status: TaskStatus;
  title: string;
  created_at: string;
  updated_at: string;
  claimed_at?: string | null;
  assignees?: string[] | null;
  assignee?: string | null;
  tags?: string[] | null;
  workspace_id?: string | null;
  awaiting_human?: boolean | null;
  awaiting_human_reason?: string | null;
  planning_active?: boolean | null;
  clarification_status?: string | null;
}

export interface ColumnMeta {
  count: number;
  /** 紧凑年龄，例如 `45m` / `12h` / `3d`；没有可解析时间时为 null。 */
  oldest: string | null;
  /** 派生待人工 + 真实待评审的数量。 */
  needsHuman: number;
}

export interface VisibleCardTags {
  channel: string;
  tags: string[];
  extra: number;
}

export type CardActionKind =
  | "confirm"
  | "review"
  | "submit"
  | "start"
  | "confirm-brief"
  | "waiting"
  | "open"
  | "none";

export interface CardAction {
  kind: CardActionKind;
  label: string;
  href?: string;
  hint?: string;
}

export type CardSignalTone = "yellow" | "red" | "gray" | "orange" | "green";

export type CardSignalKind =
  | "waiting"
  | "review"
  | "failed"
  | "planning"
  | "progress"
  | "unassigned"
  | "running"
  | "done"
  | "closed"
  | "idle";

export interface CardSignal {
  kind: CardSignalKind;
  label: string;
  tone: CardSignalTone;
}

export const DEFAULT_COLLAPSED_COLUMNS: readonly TaskStatus[] = ["done", "closed"];

function compactAgeFromMs(ms: number, now: number): string {
  const diff = Math.max(0, now - ms);
  const seconds = Math.floor(diff / 1000);
  if (seconds < 60) return "刚刚";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months}mo`;
  return `${Math.floor(months / 12)}y`;
}

/** 紧凑年龄：45m / 12h / 3d / 2mo；空值或非法时间返回 null。 */
export function compactAge(iso: string | null | undefined, now = Date.now()): string | null {
  const d = parseTime(iso);
  return d ? compactAgeFromMs(d.getTime(), now) : null;
}

/**
 * 等待起点（按 raw task.status，而不是所在列）：
 * - 待办：创建时间
 * - 进行中：认领时间，缺失时回退创建时间
 * - 待评审：最近更新时间（提交/状态变化）
 * - 终态：无
 */
export function waitingSince(task: LobbyTaskLike): string | null {
  switch (task.status) {
    case "todo":
      return task.created_at ?? null;
    case "in_progress":
      return task.claimed_at ?? task.created_at ?? null;
    case "in_review":
      return task.updated_at ?? null;
    default:
      return null;
  }
}

/** 列头摘要：计数、最久年龄、待人工数。不修改输入数组。 */
export function columnMeta(tasks: readonly LobbyTaskLike[], now: number): ColumnMeta {
  let oldestMs: number | null = null;
  let needsHuman = 0;
  for (const task of tasks) {
    if (isDerivedWaiting(task) || showsTaskReviewActions(task)) needsHuman += 1;
    const since = waitingSince(task);
    const d = parseTime(since);
    if (d && (oldestMs === null || d.getTime() < oldestMs)) oldestMs = d.getTime();
  }
  return {
    count: tasks.length,
    oldest: oldestMs === null ? null : compactAgeFromMs(oldestMs, now),
    needsHuman,
  };
}

/** 工作流步骤进度；没有步骤时返回 null。 */
export function workflowProgress(
  summary?: TaskRoleStatusSummary | null,
): { done: number; total: number } | null {
  const workflow = summary?.workflow;
  const steps = workflow?.steps ?? [];
  const total = workflow?.total_count ?? steps.length;
  if (total === 0) return null;
  return {
    done: workflow?.done_count
      ?? steps.filter((s) => isDoneStatus(s.status)).length,
    total,
  };
}

function hasFailedStep(summary?: TaskRoleStatusSummary | null): boolean {
  const workflow = summary?.workflow;
  // 只有当前仍在运行的工作流才把失败步骤视为可处理的失败信号；
  // 已终止/已完成工作流的失败步骤属于历史执行残留，不应让大厅卡片持续标红。
  if (!workflow || workflow.status !== "running") return false;
  return (workflow.steps ?? []).some(
    (s) => isFailedSliceStatus(s.status),
  );
}

function assigneeCount(task: LobbyTaskLike): number {
  return task.assignees?.length ?? (task.assignee ? 1 : 0);
}

function planningLabel(task: LobbyTaskLike): string {
  if (task.clarification_status === "in_progress") return "Cindy 正在澄清需求…";
  if (task.clarification_status === "stale") return "简报待重新确认";
  return "Cindy 正在规划工作流…";
}

/**
 * 卡面信号。优先级：
 * 派生待人工 > 真实待评审 > 终态 > 进行中失败步骤 > 规划/澄清 > 工作流进度
 * > 未指派 > 执行中 > 等待启动。
 */
export function cardSignal(
  task: LobbyTaskLike,
  summary?: TaskRoleStatusSummary | null,
): CardSignal {
  if (isDerivedWaiting(task)) {
    return { kind: "waiting", label: awaitingHumanBadge(task.awaiting_human_reason), tone: "yellow" };
  }
  if (showsTaskReviewActions(task)) {
    return { kind: "review", label: TASK_REVIEW_BADGE, tone: "yellow" };
  }
  if (task.status === "done") return { kind: "done", label: "已完成", tone: "green" };
  if (task.status === "closed") return { kind: "closed", label: "已终止", tone: "gray" };

  const progress = workflowProgress(summary);
  if (task.status === "in_progress" && hasFailedStep(summary)) {
    return { kind: "failed", label: "执行失败 · 需要处理", tone: "red" };
  }
  if (
    task.status === "todo"
    && (task.planning_active
      || task.clarification_status === "in_progress"
      || task.clarification_status === "stale")
  ) {
    return { kind: "planning", label: planningLabel(task), tone: "gray" };
  }
  if (progress) {
    return { kind: "progress", label: `步骤 ${progress.done}/${progress.total}`, tone: "orange" };
  }
  if (assigneeCount(task) === 0) {
    return { kind: "unassigned", label: "未指派", tone: "gray" };
  }
  if (task.status === "in_progress") {
    return { kind: "running", label: "执行中", tone: "orange" };
  }
  return { kind: "idle", label: "等待启动", tone: "gray" };
}

function startHint(task: LobbyTaskLike, count: number): string {
  if (count <= 1) return "直接启动该角色执行";
  if (task.clarification_status === "confirmed") {
    return "先由 Cindy 规划工作流，批准后按依赖执行";
  }
  if (task.clarification_status === "skipped") {
    return "跳过澄清，直接由 Cindy 规划工作流";
  }
  return "先由 Cindy 澄清需求并规划工作流";
}

/**
 * 主操作。必须先判 derived，再用 raw task.status：
 * 派生待人工卡片即使显示在待评审列，也只能“去确认”，不能通过/驳回。
 */
export function cardPrimaryAction(task: LobbyTaskLike): CardAction {
  if (isDerivedWaiting(task)) {
    return { kind: "confirm", label: "去确认", href: awaitingHumanActionHref(task) };
  }
  if (showsTaskReviewActions(task)) {
    return { kind: "review", label: TASK_REVIEW_BADGE };
  }
  if (task.status === "in_progress") {
    return { kind: "submit", label: "提交评审" };
  }
  if (task.status === "done" || task.status === "closed") {
    return { kind: "open", label: "打开", href: `/tasks/${task.id}` };
  }
  if (task.status === "todo") {
    const count = assigneeCount(task);
    // 规划/澄清状态优先于“未指派”：Cindy 已经在分析时不能再显示启动按钮。
    if (task.clarification_status === "stale") {
      return {
        kind: "confirm-brief",
        label: "去确认简报",
        href: `/tasks/${task.id}`,
        hint: "任务定义已变更，需要重新确认简报",
      };
    }
    if (task.clarification_status === "in_progress") {
      return {
        kind: "waiting",
        label: count === 0 ? "Cindy 正在分析…" : "等待澄清",
        hint: count === 0
          ? "Cindy 正在分析任务并建议参与角色，无需重复启动"
          : "Cindy 正在澄清需求，无需重复启动",
      };
    }
    if (task.planning_active) {
      return {
        kind: "waiting",
        label: "Cindy 正在规划…",
        hint: "Cindy 正在规划工作流，无需重复启动",
      };
    }
    if (count === 0) {
      return {
        kind: "start",
        label: "启动 Cindy 分析",
        hint: "Cindy 先分析任务并建议参与角色；你批准角色后才开始执行",
      };
    }
    return { kind: "start", label: "启动", hint: startHint(task, count) };
  }
  return { kind: "none", label: "" };
}

/** 卡面只展示频道 + 最多 max 个用户标签，并返回溢出计数。 */
export function visibleCardTags(
  task: LobbyTaskLike,
  channelLabel?: string | null,
  max = 2,
): VisibleCardTags {
  const tags = (task.tags ?? []).filter((tag) => typeof tag === "string" && tag.length > 0);
  const limit = Math.max(0, Math.floor(max));
  const shown = tags.slice(0, limit);
  return {
    channel: channelLabel?.trim() || "未归属频道",
    tags: shown,
    extra: Math.max(0, tags.length - shown.length),
  };
}

/**
 * 防御性解析折叠状态：JSON 损坏/非数组返回 null；未知状态忽略；去重。
 * null 表示“没有可用持久化值”，由 resolveCollapsed 使用默认值。
 */
export function parseCollapsed(raw: string | null | undefined): TaskStatus[] | null {
  if (raw == null) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return null;
    const out: TaskStatus[] = [];
    for (const item of parsed) {
      if (
        typeof item === "string"
        && (TASK_STATUSES as readonly string[]).includes(item)
        && !out.includes(item as TaskStatus)
      ) {
        out.push(item as TaskStatus);
      }
    }
    return out;
  } catch {
    return null;
  }
}

/** 缺失/损坏时回退默认折叠列；已持久化的空数组（全部展开）会被保留。 */
export function resolveCollapsed(raw: string | null | undefined): TaskStatus[] {
  return parseCollapsed(raw) ?? [...DEFAULT_COLLAPSED_COLUMNS];
}
