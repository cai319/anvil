/**
 * Public types for the workflow view model and execution board read models.
 */
import type { RunWait } from "../../../shared/domain/runWait";
import type { WorkflowStep } from "../../../app/api";
import type { StatusTone } from "../../../shared/domain/roleStatus";

export type WorkflowViewModelSource = "slices" | "steps";

export type LoopKind =
  | "delivery"
  | "verification"
  | "integration"
  | "refactor";

export type CyclePhase = "expand" | "migrate" | "contract";

export type LoopConcurrency = "serial" | "parallel";

export type WorkflowSliceKind = "plain" | "loop_body" | "loop_header";

export interface WorkflowStatusMeta {
  label: string;
  tone: StatusTone;
}

export interface WorkflowDisplayStatusMeta extends WorkflowStatusMeta {
  color: string;
  bg: string;
  marker?: string;
  capacity?: string;
  title?: string;
}

export type CycleAttentionKind =
  | "failed"
  | "retrying"
  | "lane_queued"
  | "rework"
  | "active";

export type SliceFailureState = "failed" | "retrying";

export type SliceAttentionKind = "failed" | "retrying" | "lane_queued";

/** #506/#508: raw remediation fields exposed by Slice/Cycle/Loop/Task APIs. */
export interface RemediationRawFields {
  evidence_remediation_count?: number | null;
  evidence_remediation_paused?: boolean | null;
  evidence_remediation_in_progress?: boolean | null;
  evidence_remediation_round?: number | null;
  evidence_remediation_strategy?: string | null;
  evidence_remediation_next_at?: string | null;
  evidence_remediation_target_slice_ids?: string[] | null;
  context_remediation_count?: number | null;
  context_remediation_paused?: boolean | null;
  context_remediation_in_progress?: boolean | null;
  context_remediation_round?: number | null;
  context_remediation_strategy?: string | null;
  context_remediation_next_at?: string | null;
  context_remediation_target_slice_ids?: string[] | null;
}

export type RemediationKind = "evidence" | "context";

export type RemediationStatus =
  | "in_progress"
  | "scheduled"
  | "paused"
  | "completed";

/**
 * #508: normalized automatic remediation display state (never rework).
 *
 * `in_progress` mirrors the backend flag (it stays true for a scheduled
 * backoff while the workflow is active); `status` separates an actively
 * running round from a persisted retry schedule, a paused schedule (switch
 * off / workflow terminated) and a completed remediation.
 */
export interface RemediationView {
  kind: RemediationKind;
  status: RemediationStatus;
  in_progress: boolean;
  count: number;
  round: number;
  strategy: string | null;
  next_at: string | null;
  target_slice_ids: string[];
  label: string;
  detail: string;
  title: string;
}

export interface RemediationCarrier {
  evidence_remediation: RemediationView | null;
  context_remediation: RemediationView | null;
  remediations: RemediationView[];
}

/** #497: parseable blocking predecessor chain for Lane-queued Slices. */
export interface BlockedPredecessorView {
  slice_id: string;
  logical_step_id: string | null;
  reason: string;
  direct_slice_id: string | null;
  direct_cycle_key: string | null;
  direct_logical_step_id: string | null;
  direct_status: string | null;
  failed_slice_id: string | null;
  failed_cycle_key: string | null;
  failed_logical_step_id: string | null;
  failed_status: string | null;
  failed_failure_reason: string | null;
  failed_next_retry_at: string | null;
  failed_retrying: boolean;
}

interface BlockedPredecessorInput {
  slice_id?: string | null;
  logical_step_id?: string | null;
  reason?: string | null;
  direct_slice_id?: string | null;
  direct_cycle_key?: string | null;
  direct_logical_step_id?: string | null;
  direct_status?: string | null;
  failed_slice_id?: string | null;
  failed_cycle_key?: string | null;
  failed_logical_step_id?: string | null;
  failed_status?: string | null;
  failed_failure_reason?: string | null;
  failed_next_retry_at?: string | null;
  failed_retrying?: boolean | null;
}

export interface WorkflowViewModelWait {
  waiting_for_human: boolean;
  waiting_reason: string | null;
  waiting_since: string | null;
}

/** slice 首轮结构化 comment 里细化出的准则（缺失/非法带非阻断 warning）。 */
export interface SliceCriteriaView {
  present: boolean;
  entry: string[];
  acceptance: string[];
  invalid: boolean;
  warning: string | null;
}

export interface WorkflowViewModelSlice extends WorkflowViewModelWait, RemediationCarrier {
  slice_id: string;
  step_id: string;
  title: string | null;
  role_slug: string | null;
  cycle_key: string;
  loop_item_id: string | null;
  logical_step_id: string | null;
  slice_kind: WorkflowSliceKind;
  slice_index: number;
  status: string;
  status_meta: WorkflowStatusMeta;
  /** #474: derived readiness for pending Slices (never persisted). */
  ready: boolean;
  blocked_reason: string | null;
  blocked: {
    state?: string | null;
    reason?: string | null;
    objectId?: string | null;
    detail?: string | null;
    evidence?: Record<string, unknown> | null;
  } | null;
  /** #496: rework observability + monotonic history; never infer from feedback. */
  rework_in_progress: boolean;
  rework_round: number;
  last_cause: string | null;
  rework_count: number;
  feedback: string | null;
  ever_done: boolean;
  /** #497: failure/retry/Lane queue attention. */
  failure_reason: string | null;
  next_retry_at: string | null;
  recovery_count: number;
  failure_state: SliceFailureState | null;
  attention_kind: SliceAttentionKind | null;
  blocked_predecessor: BlockedPredecessorView | null;
  pending_decision_id: string | null;
  criteria: SliceCriteriaView | null;
  run_id: string | null;
  runWait?: RunWait;
  subagent_hint: boolean;
  /** 原始渲染字段（详情卡/动作回调）；业务聚合只用归一化字段。 */
  step: WorkflowStep | null;
}

export interface WorkflowViewModelPhase {
  key: string;
  label: string;
  slices: WorkflowViewModelSlice[];
  status: string;
  status_meta: WorkflowStatusMeta;
  done: number;
  total: number;
  subagent_count: number;
  role_slug: string;
}

export interface WorkflowViewModelCycle extends WorkflowViewModelWait, RemediationCarrier {
  cycle_key: string;
  title: string | null;
  loop_item_id: string | null;
  status: string;
  status_meta: WorkflowStatusMeta;
  slice_count: number;
  done_count: number;
  /** #496: historical monotonic count + rework observability. */
  ever_done_count: number;
  rework_in_progress_count: number;
  rework_round: number;
  rework_in_progress: boolean;
  pending_decision_count: number;
  /** #497: all attention states for this Cycle + readiness facts. */
  active: boolean;
  attention: boolean;
  attention_kind: CycleAttentionKind | null;
  attention_states: string[];
  failed: boolean;
  retrying: boolean;
  lane_queued: boolean;
  failed_slice_count: number;
  retrying_slice_count: number;
  lane_queued_slice_count: number;
  active_slice_count: number;
  ready_slice_count: number;
  ready: boolean;
  failed_slice_ids: string[];
  retrying_slice_ids: string[];
  lane_queued_slice_ids: string[];
  active_slice_ids: string[];
  next_retry_at: string | null;
  blocked_predecessors: BlockedPredecessorView[];
  phase: CyclePhase | null;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blocked_by: string[];
  slices: WorkflowViewModelSlice[];
  active_slice: WorkflowViewModelSlice | null;
  current_slice: WorkflowViewModelSlice | null;
  attention_slice: WorkflowViewModelSlice | null;
  phase_label: string;
  role_slug: string;
  subagent_count: number;
  phases: WorkflowViewModelPhase[];
}

export interface WorkflowViewModelLoop extends WorkflowViewModelWait, RemediationCarrier {
  loop_item_id: string;
  title: string | null;
  kind: LoopKind | null;
  kind_label: string;
  parent_loop_item_id: string | null;
  depth: number;
  status: string;
  status_meta: WorkflowStatusMeta;
  body: string[];
  concurrency: LoopConcurrency;
  concurrency_label: string;
  parallel: boolean;
  slice_count: number;
  done_count: number;
  /** #496: historical monotonic count + rework observability. */
  ever_done_count: number;
  rework_in_progress_count: number;
  rework_round: number;
  pending_decision_count: number;
  /** #497: all attention Cycles + facts-derived concurrency. */
  attention_cycles: WorkflowViewModelCycle[];
  attention_cycle_keys: string[];
  active_cycle_keys: string[];
  attention_cycle_count: number;
  active_cycle_count: number;
  failed_cycle_keys: string[];
  retrying_cycle_keys: string[];
  lane_queued_cycle_keys: string[];
  rework_cycle_keys: string[];
  running_cycle_keys: string[];
  ready_cycle_keys: string[];
  failed_cycle_count: number;
  retrying_cycle_count: number;
  lane_queued_cycle_count: number;
  rework_cycle_count: number;
  running_cycle_count: number;
  ready_cycle_count: number;
  ready_slice_count: number;
  parallel_capable: boolean;
  blocked_predecessors: BlockedPredecessorView[];
  cycles: WorkflowViewModelCycle[];
  slices: WorkflowViewModelSlice[];
  current_cycle: WorkflowViewModelCycle | null;
  current_slice: WorkflowViewModelSlice | null;
  current_phase: string;
  current_progress: string;
  total_cycles: number;
  done_cycles: number;
  total_steps: number;
  done_steps: number;
  subagent_count: number;
  /** 图谱循环节点的上游 visual id（由 legacy header/依赖换算）。 */
  graph_deps: string[];
}

export type WorkflowViewModelListEntry =
  | { kind: "step"; slice: WorkflowViewModelSlice }
  | { kind: "loop"; loop: WorkflowViewModelLoop };

export interface WorkflowViewModel extends WorkflowViewModelWait, RemediationCarrier {
  workflow_id: string;
  task_id: string;
  source: WorkflowViewModelSource;
  status: string;
  status_meta: WorkflowStatusMeta;
  done_count: number;
  ever_done_count: number;
  total_count: number;
  rework_in_progress_count: number;
  pending_decision_count: number;
  /** #497: all attention Cycles across loops. */
  attention_cycles: WorkflowViewModelCycle[];
  attention_cycle_keys: string[];
  attention_cycle_count: number;
  active_cycle_count: number;
  failed_cycle_count: number;
  retrying_cycle_count: number;
  lane_queued_cycle_count: number;
  rework_cycle_count: number;
  running_cycle_count: number;
  ready_cycle_count: number;
  parallel_capable: boolean;
  loops: WorkflowViewModelLoop[];
  cycles: WorkflowViewModelCycle[];
  standalone: WorkflowViewModelSlice[];
  /** 归一化后的 slice 全集（与 loops/cycles/standalone 共享对象）。 */
  slices: WorkflowViewModelSlice[];
  /** 各状态的可执行 slice 计数（排除 loop_header）。 */
  status_counts: Record<string, number>;
  /** 列表视图的渲染顺序（静态步骤 + 循环锚点）。 */
  list_entries: WorkflowViewModelListEntry[];
  /** 执行看板（canonical cycle_id/slice_id + 共享 slices 字段）。 */
  execution: ExecutionBoard;
}

interface SliceCriteriaInput {
  present?: boolean | null;
  entry?: string[] | null;
  acceptance?: string[] | null;
  invalid?: boolean | null;
  warning?: string | null;
}

export interface WorkflowSlicesSliceInput extends RemediationRawFields {
  step_id?: string | null;
  slice_id?: string | null;
  title?: string | null;
  role_slug?: string | null;
  cycle_key?: string | null;
  loop_id?: string | null;
  loop_item_id?: string | null;
  body_step_id?: string | null;
  logical_step_id?: string | null;
  parent_slice_id?: string | null;
  slice_kind?: string | null;
  slice_index?: number | null;
  status?: string | null;
  pending_decision_id?: string | null;
  run_id?: string | null;
  subagent_hint?: boolean | null;
  cycle_spec?: Record<string, unknown> | null;
  criteria?: SliceCriteriaInput | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
  ready?: boolean | null;
  blocked_reason?: string | null;
  blocked?: {
    state?: string | null;
    reason?: string | null;
    object_id?: string | null;
    detail?: string | null;
    evidence?: Record<string, unknown> | null;
  } | null;
  rework_in_progress?: boolean | null;
  rework_round?: number | null;
  last_cause?: string | null;
  rework_count?: number | null;
  feedback?: string | null;
  ever_done?: boolean | null;
  failure_reason?: string | null;
  next_retry_at?: string | null;
  recovery_count?: number | null;
  failure_state?: string | null;
  attention_kind?: string | null;
  blocked_predecessor?: BlockedPredecessorInput | null;
}

export interface WorkflowSlicesCycleInput extends RemediationRawFields {
  cycle_key?: string | null;
  title?: string | null;
  loop_id?: string | null;
  loop_item_id?: string | null;
  status?: string | null;
  slice_count?: number | null;
  done_count?: number | null;
  ever_done_count?: number | null;
  rework_in_progress_count?: number | null;
  rework_round?: number | null;
  rework_in_progress?: boolean | null;
  pending_decision_count?: number | null;
  active?: boolean | null;
  attention?: boolean | null;
  attention_kind?: string | null;
  attention_states?: string[] | null;
  failed?: boolean | null;
  retrying?: boolean | null;
  lane_queued?: boolean | null;
  failed_slice_count?: number | null;
  retrying_slice_count?: number | null;
  lane_queued_slice_count?: number | null;
  active_slice_count?: number | null;
  ready_slice_count?: number | null;
  ready?: boolean | null;
  failed_slice_ids?: string[] | null;
  retrying_slice_ids?: string[] | null;
  lane_queued_slice_ids?: string[] | null;
  active_slice_ids?: string[] | null;
  next_retry_at?: string | null;
  blocked_predecessors?: BlockedPredecessorInput[] | null;
  delivers?: string[] | null;
  acceptance?: string[] | null;
  entry?: string[] | null;
  blocked_by?: string[] | null;
  phase?: string | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowSlicesLoopInput extends RemediationRawFields {
  loop_id?: string | null;
  loop_item_id?: string | null;
  title?: string | null;
  kind?: string | null;
  parent_loop_id?: string | null;
  parent_loop_item_id?: string | null;
  depth?: number | null;
  status?: string | null;
  cycles?: string[] | null;
  body?: string[] | null;
  concurrency?: string | null;
  slice_count?: number | null;
  done_count?: number | null;
  ever_done_count?: number | null;
  rework_in_progress_count?: number | null;
  rework_round?: number | null;
  pending_decision_count?: number | null;
  attention_cycle_keys?: string[] | null;
  active_cycle_keys?: string[] | null;
  attention_cycle_count?: number | null;
  active_cycle_count?: number | null;
  failed_cycle_keys?: string[] | null;
  retrying_cycle_keys?: string[] | null;
  lane_queued_cycle_keys?: string[] | null;
  rework_cycle_keys?: string[] | null;
  running_cycle_keys?: string[] | null;
  ready_cycle_keys?: string[] | null;
  failed_cycle_count?: number | null;
  retrying_cycle_count?: number | null;
  lane_queued_cycle_count?: number | null;
  rework_cycle_count?: number | null;
  running_cycle_count?: number | null;
  ready_cycle_count?: number | null;
  ready_slice_count?: number | null;
  parallel_capable?: boolean | null;
  blocked_predecessors?: BlockedPredecessorInput[] | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowSlicesModelInput extends RemediationRawFields {
  workflow_id?: string | null;
  task_id?: string | null;
  loops?: ReadonlyArray<WorkflowSlicesLoopInput> | null;
  cycles?: ReadonlyArray<WorkflowSlicesCycleInput> | null;
  slices?: ReadonlyArray<WorkflowSlicesSliceInput> | null;
  done_count?: number | null;
  ever_done_count?: number | null;
  rework_in_progress_count?: number | null;
  total_count?: number | null;
  aggregate_status?: string | null;
  pending_decision_count?: number | null;
  attention_cycle_keys?: string[] | null;
  attention_cycle_count?: number | null;
  active_cycle_count?: number | null;
  failed_cycle_count?: number | null;
  retrying_cycle_count?: number | null;
  lane_queued_cycle_count?: number | null;
  rework_cycle_count?: number | null;
  running_cycle_count?: number | null;
  ready_cycle_count?: number | null;
  parallel_capable?: boolean | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowStepInput extends RemediationRawFields {
  step_id: string;
  title?: string | null;
  role_slug?: string | null;
  cycle_key?: string | null;
  loop_item_id?: string | null;
  loop_id?: string | null;
  logical_step_id?: string | null;
  body_step_id?: string | null;
  source_step_id?: string | null;
  parent_slice_id?: string | null;
  slice_kind?: string | null;
  slice_index?: number | null;
  status?: string | null;
  pending_decision_id?: string | null;
  run_id?: string | null;
  subagent_hint?: boolean | null;
  criteria?: SliceCriteriaInput | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
  ready?: boolean | null;
  blocked_reason?: string | null;
  blocked?: {
    state?: string | null;
    reason?: string | null;
    object_id?: string | null;
    objectId?: string | null;
    detail?: string | null;
    evidence?: Record<string, unknown> | null;
  } | null;
  rework_in_progress?: boolean | null;
  rework_round?: number | null;
  last_cause?: string | null;
  rework_count?: number | null;
  feedback?: string | null;
  ever_done?: boolean | null;
  failure_reason?: string | null;
  next_retry_at?: string | null;
  recovery_count?: number | null;
  failure_state?: string | null;
  attention_kind?: string | null;
  blocked_predecessor?: BlockedPredecessorInput | null;
}

export interface WorkflowFallbackInput extends RemediationRawFields {
  id?: string | null;
  task_id?: string | null;
  steps?: ReadonlyArray<WorkflowStepInput> | null;
  aggregate_status?: string | null;
  done_count?: number | null;
  ever_done_count?: number | null;
  total_count?: number | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}


export interface WorkingSetView {
  available: boolean;
  version: number | null;
  label: string;
  tone: StatusTone;
}

export interface EvidenceView {
  available: boolean;
  status: string | null;
  label: string;
  tone: StatusTone;
}

export interface CandidateView {
  available: boolean;
  ref: string | null;
  status: string | null;
  label: string;
  tone: StatusTone;
}

export interface SubIssueCard {
  deliverables: string[];
  blockers: string[];
  hasDeliverables: boolean;
  hasBlockers: boolean;
}

export interface ExecutionSliceView {
  sliceId: string;
  stepId: string | null;
  logicalStepId: string | null;
  cycleId: string | null;
  cycleKey: string | null;
  loopItemId: string | null;
  isEntrySlice: boolean;
  status: string;
  roleSlug: string | null;
  title: string | null;
  sliceKind: string | null;
  sliceIndex: number | null;
  dependsOn: string[];
  cycleBlockedBy: string[];
  /** #474: derived readiness + Blocked(reason) from the Slice readiness oracle. */
  ready: boolean;
  blockedReason: string | null;
  blocked: {
    state?: string | null;
    reason?: string | null;
    objectId?: string | null;
    detail?: string | null;
    evidence?: Record<string, unknown> | null;
  } | null;
  runId: string | null;
  subagentHint?: boolean;
  runWait?: RunWait;
  /** #496: rework observability + monotonic history. */
  reworkInProgress: boolean;
  reworkRound: number;
  lastCause: string | null;
  reworkCount: number;
  feedback: string | null;
  everDone: boolean;
  workingSet: WorkingSetView;
  evidence: EvidenceView;
  candidate: CandidateView;
  pendingDecisionId: string | null;
  waitingForHuman: boolean;
  waitingReason: string | null;
  waitingSince: string | null;
  cyclePhase: CyclePhase | null;
  /** #508: automatic evidence/context remediation status (distinct from rework). */
  remediations: RemediationView[];
}

export interface ExecutionCycleView {
  cycleId: string;
  cycleKey: string | null;
  loopItemId: string | null;
  title: string | null;
  state: string;
  status: string;
  sliceCount: number;
  doneCount: number;
  everDoneCount: number;
  reworkInProgressCount: number;
  reworkRound: number;
  reworkInProgress: boolean;
  entrySliceId: string | null;
  entryLogicalStepId: string | null;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blockedBy: string[];
  splitPlanId: string | null;
  workingSet: WorkingSetView;
  evidence: EvidenceView;
  candidate: CandidateView;
  subIssue: SubIssueCard;
  slices: ExecutionSliceView[];
  phase: CyclePhase | null;
  pendingDecisionCount: number;
  waitingForHuman: boolean;
  waitingReason: string | null;
  waitingSince: string | null;
  /** #508: automatic evidence/context remediation status (distinct from rework). */
  remediations: RemediationView[];
}

export interface ExecutionLoopView {
  loopItemId: string;
  status: string;
  sliceCount: number;
  doneCount: number;
  everDoneCount: number;
  reworkInProgressCount: number;
  reworkRound: number;
  cycleCount: number;
  /** #508: automatic evidence/context remediation status (distinct from rework). */
  remediations: RemediationView[];
}

export type ExecutionPhase = "empty" | "published" | "running" | "done";

export interface ExecutionBoard {
  workflowId: string;
  cycles: ExecutionCycleView[];
  standalone: ExecutionSliceView[];
  unmatched: ExecutionSliceView[];
  loops: ExecutionLoopView[];
  totalCycles: number;
  totalSlices: number;
  phase: ExecutionPhase;
  phaseLabel: string;
}

export interface WorkflowExecutionInput {
  cycles?: unknown;
  slices?: unknown;
}
