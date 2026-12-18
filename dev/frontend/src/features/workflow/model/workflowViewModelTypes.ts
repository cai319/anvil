/**
 * Public types for the workflow view model and execution board read models.
 */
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

export interface WorkflowViewModelSlice extends WorkflowViewModelWait {
  slice_id: string;
  step_id: string;
  title: string | null;
  role_slug: string | null;
  cycle_key: string;
  loop_id: string | null;
  body_step_id: string | null;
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
  } | null;
  /** #496: rework observability + monotonic history; never infer from feedback. */
  rework_in_progress: boolean;
  rework_round: number;
  last_cause: string | null;
  rework_count: number;
  feedback: string | null;
  ever_done: boolean;
  pending_decision_id: string | null;
  criteria: SliceCriteriaView | null;
  run_id: string | null;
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

export interface WorkflowViewModelCycle extends WorkflowViewModelWait {
  cycle_key: string;
  title: string | null;
  loop_id: string | null;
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
  phase: CyclePhase | null;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blocked_by: string[];
  slices: WorkflowViewModelSlice[];
  active_slice: WorkflowViewModelSlice | null;
  current_slice: WorkflowViewModelSlice | null;
  phase_label: string;
  role_slug: string;
  subagent_count: number;
  phases: WorkflowViewModelPhase[];
}

export interface WorkflowViewModelLoop extends WorkflowViewModelWait {
  loop_id: string;
  kind: LoopKind | null;
  kind_label: string;
  parent_loop_id: string | null;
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

export interface WorkflowViewModel extends WorkflowViewModelWait {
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

export interface WorkflowSlicesSliceInput {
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
  } | null;
  rework_in_progress?: boolean | null;
  rework_round?: number | null;
  last_cause?: string | null;
  rework_count?: number | null;
  feedback?: string | null;
  ever_done?: boolean | null;
}

export interface WorkflowSlicesCycleInput {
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
  delivers?: string[] | null;
  acceptance?: string[] | null;
  entry?: string[] | null;
  blocked_by?: string[] | null;
  phase?: string | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowSlicesLoopInput {
  loop_id?: string | null;
  loop_item_id?: string | null;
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
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowSlicesModelInput {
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
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

export interface WorkflowStepInput {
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
  } | null;
  rework_in_progress?: boolean | null;
  rework_round?: number | null;
  last_cause?: string | null;
  rework_count?: number | null;
  feedback?: string | null;
  ever_done?: boolean | null;
}

export interface WorkflowFallbackInput {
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
  } | null;
  runId: string | null;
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
