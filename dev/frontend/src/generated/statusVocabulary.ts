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

export const STATUS_VOCABULARY = {
  task: TASK_STATUSES,
  run: RUN_STATUSES,
  workflow: WORKFLOW_STATUSES,
  step: WORKFLOW_STEP_STATUSES,
  claim: CLAIM_STATUSES,
  roleRuntime: ROLE_RUNTIME_STATUSES,
  taskRoleState: TASK_ROLE_STATES,
} as const;
