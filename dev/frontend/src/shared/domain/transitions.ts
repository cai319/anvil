/**
 * Persisted status transitions and completions, aligned with backend
 * `workflow_state` / `slice_state` / `workflow_definition` writes (#467 C4).
 *
 * `ready` and `Blocked(reason)` are derived (see `readiness.ts`) and never
 * appear in this transition table.
 */
import {
  RUN_STATUSES,
  SLICE_DONE_STATUSES,
  TASK_STATUSES,
  WORKFLOW_STATUSES,
  type RunStatus,
  type SliceStatus,
  type TaskStatus,
  type WorkflowStatus,
} from "./vocabulary";

const DONE_SLICE = new Set<string>(SLICE_DONE_STATUSES);
const RUN_ACTIVE = new Set<string>([
  "created",
  "projecting",
  "running",
  "submitted",
  "reviewing",
  "suspended",
]);

/** Persisted slice transitions observed in backend writes. */
export const SLICE_TRANSITIONS: Record<SliceStatus, readonly SliceStatus[]> = {
  pending: ["running", "submitted", "failed", "skipped"],
  running: ["submitted", "approved", "failed"],
  submitted: ["approved", "rejected", "failed", "pending"],
  rejected: ["pending", "skipped"],
  failed: ["pending"],
  approved: [],
  skipped: [],
};

function asSliceStatus(value: unknown): SliceStatus | null {
  return typeof value === "string" && value in SLICE_TRANSITIONS
    ? (value as SliceStatus)
    : null;
}

export function isDoneSliceStatus(status: unknown): status is SliceStatus {
  return typeof status === "string" && DONE_SLICE.has(status);
}

export function isTerminalSliceStatus(status: unknown): status is SliceStatus {
  return isDoneSliceStatus(status);
}

/** A slice currently occupying attention (RUNNING/SUBMITTED/REJECTED/FAILED). */
export function isActiveSliceStatus(status: unknown): boolean {
  return status === "running" || status === "submitted"
    || status === "rejected" || status === "failed";
}

/** Failure-ish slice statuses used for retry/failure UI. */
export function isFailedSliceStatus(status: unknown): boolean {
  return status === "failed" || status === "rejected";
}

export function nextSliceStatuses(status: unknown): readonly SliceStatus[] {
  const current = asSliceStatus(status);
  return current ? SLICE_TRANSITIONS[current] : [];
}

export function canTransitionSlice(from: unknown, to: unknown): boolean {
  const source = asSliceStatus(from);
  const target = asSliceStatus(to);
  if (!source || !target) return false;
  return SLICE_TRANSITIONS[source].includes(target);
}

export function isTerminalWorkflowStatus(status: unknown): status is WorkflowStatus {
  return status === "done" || status === "terminated";
}

export function isTerminalTaskStatus(status: unknown): status is TaskStatus {
  return status === "done" || status === "closed";
}

export function isTerminalCycleStatus(status: unknown): boolean {
  return status === "rejected";
}

export function isRunActiveStatus(status: unknown): status is RunStatus {
  return typeof status === "string" && RUN_ACTIVE.has(status);
}

const AGGREGATE_PRIORITY = ["failed", "rejected", "running", "submitted"] as const;

/**
 * Cycle/Loop aggregate priority, identical to backend
 * `slice_state.aggregate_status`: failed > rejected > running > submitted >
 * all done > pending.
 */
export function aggregateSliceStatus(
  statuses: ReadonlyArray<string | null | undefined>,
): "pending" | "submitted" | "running" | "rejected" | "failed" | "approved" {
  const values = statuses.map((status) => (status ? String(status) : "pending"));
  for (const wanted of AGGREGATE_PRIORITY) {
    if (values.includes(wanted)) return wanted;
  }
  if (values.length > 0 && values.every((status) => DONE_SLICE.has(status))) {
    return "approved";
  }
  return "pending";
}

/** Exhaustive checks used by type guards and tests. */
export const KNOWN_STATUS_SETS = {
  task: new Set<string>(TASK_STATUSES),
  workflow: new Set<string>(WORKFLOW_STATUSES),
  run: new Set<string>(RUN_STATUSES),
  slice: new Set<string>(Object.keys(SLICE_TRANSITIONS)),
} as const;
