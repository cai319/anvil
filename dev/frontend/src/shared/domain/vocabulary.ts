/**
 * Single frontend vocabulary table for persisted statuses and derived
 * readiness/Blocked(reason) (#467 C4 / #488).
 *
 * Persisted status sets come from the backend-generated module
 * (`src/generated/statusVocabulary.ts`) so the wire enums cannot drift. Derived
 * readiness facts (`ready` / `Blocked(reason)`) never persist; they are pinned
 * here to the architecture contract in #467 and produced by
 * `readiness.ts`.
 */
import {
  BACKGROUND_JOB_STATUSES,
  CLAIM_STATUSES,
  DISPATCH_STATUSES,
  FINDING_STATUSES,
  INBOX_KINDS,
  MENTION_STATES,
  ROLE_RUNTIME_STATUSES,
  RUN_STATUSES,
  SANDBOX_JOB_STATUSES,
  STATUS_VOCABULARY,
  TASK_ROLE_STATES,
  TASK_STATUSES,
  TERMINAL_BACKGROUND_JOB_STATUSES,
  WORKFLOW_STATUSES,
  WORKFLOW_STEP_STATUSES,
  type BackgroundJobStatus,
  type ClaimStatus,
  type DispatchStatus,
  type FindingStatus,
  type InboxKind,
  type MentionState,
  type RoleRuntimeStatus,
  type RunStatus,
  type SandboxJobStatus,
  type TaskRoleState,
  type TaskStatus,
  type WorkflowStatus,
  type WorkflowStepStatus,
} from "../../generated/statusVocabulary";

export {
  BACKGROUND_JOB_STATUSES,
  CLAIM_STATUSES,
  DISPATCH_STATUSES,
  FINDING_STATUSES,
  INBOX_KINDS,
  MENTION_STATES,
  ROLE_RUNTIME_STATUSES,
  RUN_STATUSES,
  SANDBOX_JOB_STATUSES,
  STATUS_VOCABULARY,
  TASK_ROLE_STATES,
  TASK_STATUSES,
  TERMINAL_BACKGROUND_JOB_STATUSES,
  WORKFLOW_STATUSES,
  WORKFLOW_STEP_STATUSES,
};
export type {
  BackgroundJobStatus,
  ClaimStatus,
  DispatchStatus,
  FindingStatus,
  InboxKind,
  MentionState,
  RoleRuntimeStatus,
  RunStatus,
  SandboxJobStatus,
  TaskRoleState,
  TaskStatus,
  WorkflowStatus,
  WorkflowStepStatus,
};

/**
 * Slice is the single physical execution unit (#467 C1/C4). Its persisted
 * status vocabulary is the same wire enum as workflow steps; the alias names
 * the canonical `workflow_slices.status` column in frontend code.
 */
export const SLICE_STATUSES = WORKFLOW_STEP_STATUSES;
export type SliceStatus = WorkflowStepStatus;

/** Persisted Cycle statuses (C4: planned | published | rejected). */
export const CYCLE_STATUSES = ["planned", "published", "rejected"] as const;
export type CycleStatus = (typeof CYCLE_STATUSES)[number];

/**
 * Derived scheduler readiness reasons (C4 / readiness pure function).
 * These are never written to the database.
 */
export const BLOCKED_REASONS = [
  "dependency",
  "failed_dependency",
  "lane_barrier",
  "cycle_gate",
  "retry_backoff",
  "awaiting_human",
  "role_busy",
  "runtime_busy",
  "budget",
] as const;
export type BlockedReason = (typeof BLOCKED_REASONS)[number];

/** Completion terminal statuses for slices (and derived Cycle/Loop aggregates). */
export const SLICE_DONE_STATUSES = ["approved", "skipped"] as const;
export const SLICE_TERMINAL_STATUSES = SLICE_DONE_STATUSES;
export const WORKFLOW_TERMINAL_STATUSES = ["done", "terminated"] as const;
export const TASK_TERMINAL_STATUSES = ["done", "closed"] as const;

/** Decision authority literal shared by workflow steps and gate packets. */
export const DECISION_AUTHORITIES = ["ai", "human", "joint", ""] as const;
export type DecisionAuthorityValue = (typeof DECISION_AUTHORITIES)[number];

/** Slice-level human decision lifecycle (DecisionRequestOut.state). */
export const DECISION_STATES = [
  "pending",
  "answered",
  "superseded",
  "cancelled",
] as const;
export type DecisionState = (typeof DECISION_STATES)[number];

export function deriveVocabulary() {
  return {
    task: TASK_STATUSES,
    run: RUN_STATUSES,
    workflow: WORKFLOW_STATUSES,
    slice: SLICE_STATUSES,
    cycle: CYCLE_STATUSES,
    claim: CLAIM_STATUSES,
    roleRuntime: ROLE_RUNTIME_STATUSES,
    taskRoleState: TASK_ROLE_STATES,
    sandboxJob: SANDBOX_JOB_STATUSES,
    backgroundJob: BACKGROUND_JOB_STATUSES,
    dispatch: DISPATCH_STATUSES,
    finding: FINDING_STATUSES,
    mentionState: MENTION_STATES,
    inboxKind: INBOX_KINDS,
    blockedReason: BLOCKED_REASONS,
    decisionAuthority: DECISION_AUTHORITIES,
    decisionState: DECISION_STATES,
  } as const;
}
