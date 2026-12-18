/**
 * Central decision rules (#467 C8 / C9 / #488): decision state labels and
 * answerability, decision-authority resolution (including human-only L1 gates),
 * reviewable-slice rules and derived awaiting-human lobby rules.
 *
 * Pure functions only; components and view models consume these instead of
 * re-deriving authority/eligibility inline.
 */
import {
  DECISION_STATES,
  type DecisionState,
  type TaskStatus,
} from "./vocabulary";
import { taskTabHref } from "./taskTab";

export { DECISION_LABELS } from "./labels";
import { DECISION_LABELS } from "./labels";

// ---- Slice-level decision state -----------------------------------------

const DECISION_STATE_LABELS: Record<DecisionState, string> = {
  pending: "等待答复",
  answered: "已答复",
  superseded: "已被新请求取代",
  cancelled: "已取消",
};

export function normalizeDecisionState(state?: string | null): DecisionState {
  return typeof state === "string"
    && (DECISION_STATES as readonly string[]).includes(state)
    ? (state as DecisionState)
    : "pending";
}

/** 决策状态中文标签；未知/缺失按 pending 处理。 */
export function decisionStateLabel(state?: string | null): string {
  return DECISION_STATE_LABELS[normalizeDecisionState(state)];
}

/** 只有 pending 的决策卡可以继续答复；已答复/取代/取消都只读。 */
export function canAnswerDecision(state?: string | null): boolean {
  return normalizeDecisionState(state) === "pending";
}

// ---- Decision authority / HITL gating -----------------------------------

export interface DecisionStepLike {
  decision_authority?: string | null;
  gate?: boolean | null;
  kind?: string | null;
}

export interface DecisionPacketLike {
  authority?: string | null;
}

export type ResolvedDecisionAuthority = "ai" | "human" | "joint";

function knownAuthority(value: unknown): ResolvedDecisionAuthority | null {
  if (value === "ai" || value === "human" || value === "joint") return value;
  return null;
}

/**
 * Resolve the effective authority of a reviewable slice.
 * Packet authority wins, then the step override, then gate/kind defaults.
 * Unknown values never grant AI autonomy: they fall back to human.
 */
export function resolveDecisionAuthority(
  step?: DecisionStepLike | null,
  packet?: DecisionPacketLike | null,
): ResolvedDecisionAuthority {
  const fromPacket = knownAuthority(packet?.authority);
  if (fromPacket) return fromPacket;
  const fromStep = knownAuthority(step?.decision_authority);
  if (fromStep) return fromStep;
  if (step?.gate) return "human";
  if (step?.kind === "decision") return "ai";
  return "human";
}

/** Short label used in compact graph/step banners. */
export function decisionAuthorityShortLabel(authority?: string | null): string {
  switch (knownAuthority(authority) ?? "human") {
    case "ai":
      return "AI";
    case "joint":
      return "联合";
    case "human":
    default:
      return "人工";
  }
}

export function decisionAuthorityLabel(authority?: string | null): string {
  const value = knownAuthority(authority) || "human";
  switch (value) {
    case "ai":
      return "AI 决策";
    case "joint":
      return "联合决策";
    case "human":
    default:
      return "人工决策";
  }
}

/** L1 human-only decisions are never downgraded by execution autonomy. */
export function isHumanOnlyDecision(
  step?: DecisionStepLike | null,
  packet?: DecisionPacketLike | null,
): boolean {
  return resolveDecisionAuthority(step, packet) === "human";
}

/** Human or joint authority requires a human disposition. */
export function requiresHumanApproval(
  step?: DecisionStepLike | null,
  packet?: DecisionPacketLike | null,
): boolean {
  return resolveDecisionAuthority(step, packet) !== "ai";
}

/** Only AI authority may proceed without human disposition. */
export function canAutoDecide(
  step?: DecisionStepLike | null,
  packet?: DecisionPacketLike | null,
): boolean {
  return resolveDecisionAuthority(step, packet) === "ai";
}

export function decisionLabel(decision?: string | null): string {
  const key = String(decision ?? "");
  return (DECISION_LABELS as Record<string, string>)[key] ?? key;
}

// ---- Reviewable slices --------------------------------------------------

export interface ReviewableSliceLike extends DecisionStepLike {
  status?: string | null;
}

/**
 * A slice opens the review drawer when it is an active gate submission or a
 * human-decision step; historical executions are always read-only.
 */
export function isReviewableSlice(
  slice: ReviewableSliceLike | null | undefined,
  isHistory = false,
): boolean {
  if (!slice || isHistory) return false;
  const status = String(slice.status ?? "");
  if (slice.gate && status === "submitted") return true;
  return slice.kind === "decision"
    && (status === "submitted" || status === "running");
}

// ---- Derived awaiting-human lobby rules (#287) --------------------------

export type AwaitingHumanReason =
  | "decision"
  | "gate"
  | "acceptance"
  | "mention"
  | "slice_decision"
  | "findings";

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

/** Real task-level review copy, distinct from derived waiting cards. */
export const TASK_REVIEW_BADGE = "待任务评审";

export function awaitingHumanReasonLabel(reason: string | null | undefined): string {
  return REASON_LABEL[reason as AwaitingHumanReason] ?? GENERIC_REASON_LABEL;
}

export function awaitingHumanBadge(reason: string | null | undefined): string {
  return `待人工确认 · ${awaitingHumanReasonLabel(reason)}`;
}

export function isDerivedWaiting(task: AwaitingHumanTask): boolean {
  if (!task.awaiting_human) return false;
  return task.status !== "in_review"
    && task.status !== "done"
    && task.status !== "closed";
}

export function showsTaskReviewActions(task: AwaitingHumanTask): boolean {
  return task.status === "in_review" && !isDerivedWaiting(task);
}

export function lobbyColumnFor(task: AwaitingHumanTask): TaskStatus {
  return isDerivedWaiting(task) ? "in_review" : task.status;
}

export function isTaskCardDraggable(task: AwaitingHumanTask): boolean {
  return !isDerivedWaiting(task);
}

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
