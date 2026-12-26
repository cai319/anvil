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

export const CYCLE_STATUSES = [
  "planned",
  "published",
  "rejected",
] as const;
export type CycleStatus = (typeof CYCLE_STATUSES)[number];

export const SPLIT_PLAN_STATUSES = [
  "planned",
  "validated",
  "published",
  "rejected",
] as const;
export type SplitPlanStatus = (typeof SPLIT_PLAN_STATUSES)[number];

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
  "busy_other_cycle",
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

export const BACKGROUND_JOB_STATUSES = [
  "queued",
  "running",
  "succeeded",
  "failed",
  "timed_out",
  "canceled",
] as const;
export type BackgroundJobStatus = (typeof BACKGROUND_JOB_STATUSES)[number];

export const TERMINAL_BACKGROUND_JOB_STATUSES = [
  "succeeded",
  "failed",
  "timed_out",
  "canceled",
] as const;
export type TerminalBackgroundJobStatus = (typeof TERMINAL_BACKGROUND_JOB_STATUSES)[number];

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

export const INBOX_KINDS = [
  "review",
  "delegation",
  "delegation_request",
  "mention",
  "notification",
  "draft",
  "lesson",
  "proposal",
  "gate",
  "decision",
  "action",
  "finding",
  "finding_board",
  "quality_review",
  "rsi_candidate",
  "runtime_proposal",
  "poc_job",
  "slice_decision",
  "governance_block",
  "blocker",
  "clarification",
] as const;
export type InboxKind = (typeof INBOX_KINDS)[number];

export const INBOX_KIND_META = {
  "review": { "label": "评审", "bucket": "decide" },
  "delegation": { "label": "验收", "bucket": "decide" },
  "delegation_request": { "label": "待委派", "bucket": "follow" },
  "mention": { "label": "@我", "bucket": "respond" },
  "notification": { "label": "通知", "bucket": "notice" },
  "draft": { "label": "草案", "bucket": "decide" },
  "lesson": { "label": "经验", "bucket": "decide" },
  "proposal": { "label": "提案", "bucket": "decide" },
  "gate": { "label": "审核门", "bucket": "decide" },
  "decision": { "label": "决策", "bucket": "decide" },
  "slice_decision": { "label": "待决策", "bucket": "decide" },
  "clarification": { "label": "简报", "bucket": "decide" },
  "action": { "label": "操作", "bucket": "decide" },
  "finding": { "label": "问题板", "bucket": "board" },
  "finding_board": { "label": "问题板", "bucket": "board" },
  "quality_review": { "label": "决策与复核", "bucket": "decide" },
  "governance_block": { "label": "阻塞", "bucket": "follow" },
  "blocker": { "label": "阻塞升级", "bucket": "follow" },
  "rsi_candidate": { "label": "角色演化", "bucket": "follow" },
  "runtime_proposal": { "label": "运行时", "bucket": "follow" },
  "poc_job": { "label": "PoC", "bucket": "decide" },
} as const;
export type InboxBucket = (typeof INBOX_KIND_META)[InboxKind]["bucket"];

export function inboxKindLabel(kind: InboxKind): string {
  return INBOX_KIND_META[kind].label;
}

export function bucketOf(kind: InboxKind): InboxBucket {
  return INBOX_KIND_META[kind].bucket;
}

export const STATUS_VOCABULARY = {
  task: TASK_STATUSES,
  run: RUN_STATUSES,
  workflow: WORKFLOW_STATUSES,
  step: WORKFLOW_STEP_STATUSES,
  cycle: CYCLE_STATUSES,
  splitPlan: SPLIT_PLAN_STATUSES,
  claim: CLAIM_STATUSES,
  roleRuntime: ROLE_RUNTIME_STATUSES,
  taskRoleState: TASK_ROLE_STATES,
  sandboxJob: SANDBOX_JOB_STATUSES,
  backgroundJob: BACKGROUND_JOB_STATUSES,
  dispatch: DISPATCH_STATUSES,
  finding: FINDING_STATUSES,
  mentionState: MENTION_STATES,
  inboxKind: INBOX_KINDS,
} as const;
