// AUTO-GENERATED FILE - DO NOT EDIT BY HAND.
// Source: dev/backend/anvil/status_vocab.py
// Regenerate: cd dev && .venv/bin/python scripts/gen_status_vocab.py

export const TASK_STATUSES = [
  "todo",
  "in_progress",
  "in_review",
  "done",
  "closed",
] as const;
export type TaskStatus = (typeof TASK_STATUSES)[number];

export const RUN_STATUSES = [
  "created",
  "projecting",
  "running",
  "submitted",
  "reviewing",
  "suspended",
  "completed",
  "failed",
  "abandoned",
] as const;
export type RunStatus = (typeof RUN_STATUSES)[number];

export const WORKFLOW_STATUSES = [
  "running",
  "done",
  "terminated",
] as const;
export type WorkflowStatus = (typeof WORKFLOW_STATUSES)[number];

export const WORKFLOW_STEP_STATUSES = [
  "pending",
  "running",
  "submitted",
  "approved",
  "rejected",
  "failed",
  "skipped",
] as const;
export type WorkflowStepStatus = (typeof WORKFLOW_STEP_STATUSES)[number];

export const CLAIM_STATUSES = [
  "pending",
  "working",
  "submitted",
  "released",
  "approved",
] as const;
export type ClaimStatus = (typeof CLAIM_STATUSES)[number];

export const ROLE_RUNTIME_STATUSES = [
  "starting",
  "idle",
  "busy",
  "dead",
] as const;
export type RoleRuntimeStatus = (typeof ROLE_RUNTIME_STATUSES)[number];

export const TASK_ROLE_STATES = [
  "working",
  "closed",
  "done",
  "rework",
  "failed",
  "queued",
  "retry",
  "waiting_human",
  "not_involved",
  "released",
  "return_pending",
  "idle",
  "todo",
] as const;
export type TaskRoleState = (typeof TASK_ROLE_STATES)[number];

export const SANDBOX_JOB_STATUSES = [
  "queued",
  "waiting_approval",
  "running",
  "succeeded",
  "failed",
  "canceled",
  "rejected",
] as const;
export type SandboxJobStatus = (typeof SANDBOX_JOB_STATUSES)[number];

export const DISPATCH_STATUSES = [
  "none",
  "open",
  "return_ready",
  "returning",
  "returned",
  "no_return",
  "cancelled",
] as const;
export type DispatchStatus = (typeof DISPATCH_STATUSES)[number];

export const FINDING_STATUSES = [
  "draft",
  "submitted",
  "confirmed",
  "false_positive",
  "changes_requested",
  "withdrawn",
] as const;
export type FindingStatus = (typeof FINDING_STATUSES)[number];

export const MENTION_STATES = [
  "live",
  "answered",
  "superseded",
  "suppressed",
] as const;
export type MentionState = (typeof MENTION_STATES)[number];

export const STATUS_VOCABULARY = {
  task: TASK_STATUSES,
  run: RUN_STATUSES,
  workflow: WORKFLOW_STATUSES,
  step: WORKFLOW_STEP_STATUSES,
  claim: CLAIM_STATUSES,
  roleRuntime: ROLE_RUNTIME_STATUSES,
  taskRoleState: TASK_ROLE_STATES,
  sandboxJob: SANDBOX_JOB_STATUSES,
  dispatch: DISPATCH_STATUSES,
  finding: FINDING_STATUSES,
  mentionState: MENTION_STATES,
} as const;
