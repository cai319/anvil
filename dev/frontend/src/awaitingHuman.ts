/**
 * Derived 「待人工确认」 presentation (#287).
 *
 * The backend exposes additive ``awaiting_human`` / ``awaiting_human_reason``
 * fields on the task read model. The lobby keeps five status columns; a derived
 * waiting card is shown inside the 「待评审」 column next to real ``in_review``
 * cards, but with different copy and no task-review actions. `tasks.status` is
 * never rewritten by the UI.
 *
 * Pure functions only so the behaviour is covered by the repo's Vitest setup
 * (the frontend deliberately has no DOM component tests).
 */
import type { TaskStatus } from "./generated/statusVocabulary";
import { taskTabHref } from "./taskTab";

export type AwaitingHumanReason =
  | "decision"
  | "gate"
  | "acceptance"
  | "mention"
  | "slice_decision"
  | "findings";

/** Structural view of the task fields this module needs. */
export interface AwaitingHumanTask {
  id: string;
  status: TaskStatus;
  awaiting_human?: boolean | null;
  awaiting_human_reason?: string | null;
}

const REASON_LABEL: Record<AwaitingHumanReason, string> = {
  decision: "待决策",
  gate: "待审核",
  acceptance: "待最终验收",
  mention: "待回复",
  slice_decision: "待决策",
  findings: "待确认发现",
};

const GENERIC_REASON_LABEL = "待确认";

/**
 * Real task-level review copy. Derived waiting cards use
 * :func:`awaitingHumanBadge` instead, so the two never read the same.
 */
export const TASK_REVIEW_BADGE = "待任务评审";

/** Human-facing short text for the waiting reason. */
export function awaitingHumanReasonLabel(reason: string | null | undefined): string {
  return REASON_LABEL[reason as AwaitingHumanReason] ?? GENERIC_REASON_LABEL;
}

/** Badge copy for a derived card: 「待人工确认 · 原因」. */
export function awaitingHumanBadge(reason: string | null | undefined): string {
  return `待人工确认 · ${awaitingHumanReasonLabel(reason)}`;
}

/**
 * A derived waiting card: the API reports a human wait while the task is still
 * ``in_progress``. Real ``in_review`` / terminal tasks are never derived.
 */
export function isDerivedWaiting(task: AwaitingHumanTask): boolean {
  if (!task.awaiting_human) return false;
  return task.status !== "in_review"
    && task.status !== "done"
    && task.status !== "closed";
}

/**
 * Pass/reject actions belong to real task-level review only. Derived cards
 * must not offer them (the workflow is still running).
 */
export function showsTaskReviewActions(task: AwaitingHumanTask): boolean {
  return task.status === "in_review" && !isDerivedWaiting(task);
}

/** Derived cards are moved into the 「待评审」 column for display. */
export function lobbyColumnFor(task: AwaitingHumanTask): TaskStatus {
  return isDerivedWaiting(task) ? "in_review" : task.status;
}

/**
 * Dragging to 「完成」 triggers a task-level review; derived cards are not
 * draggable so an accidental drop cannot complete a running workflow.
 */
export function isTaskCardDraggable(task: AwaitingHumanTask): boolean {
  return !isDerivedWaiting(task);
}

/** 「去确认」 destination: decision/gate → inbox, mention → chat, findings → board. */
export function awaitingHumanActionHref(task: AwaitingHumanTask): string {
  switch (task.awaiting_human_reason) {
    case "mention":
      return taskTabHref(task.id, "chat");
    case "findings":
      return taskTabHref(task.id, "findings");
    default:
      return "/inbox";
  }
}
