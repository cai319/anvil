import { BASE, authFetch, json, req } from "../../../shared/api/http";
import { callOperation } from "../../../shared/api/generatedClient";
import type { Schemas } from "../../../shared/api/http";
import type { RoleSuggestionBlocker } from "../../roles-runtime/api/roles";
import { normalizeWorkflowStatus } from "../../../shared/domain/labels";
import type { WorkflowStatus } from "../../../shared/domain/vocabulary";

/** 工作流步骤状态：由后端单一来源生成的枚举派生。 */
export type { WorkflowStepStatus } from "../../../generated/statusVocabulary";

export type WorkflowStep = Required<Schemas["WorkflowStepOut"]> & {
  role_slug: string;
  artifact?: ArtifactSpec | null;
  artifact_verification?: ArtifactVerification | null;
};

/** 工作流状态：由生成词表派生，只有 running/done/terminated（历史 failed 读取时归一）。 */
export type { WorkflowStatus } from "../../../generated/statusVocabulary";

export type Workflow = Required<Omit<Schemas["WorkflowOut"], "steps" | "status">> & {
  status: WorkflowStatus;
  steps: WorkflowStep[];
};

/** #448: compact workflow polling row (no heavy definition/detail fields). */
export type WorkflowSummaryStep = Schemas["WorkflowStepSummaryOut"];

/**
 * #448: compact workflow polling payload from
 * /tasks/{tid}/workflow/summary. Derived from the generated response model; the
 * only frontend coupling is normalizing the persisted status union and the
 * summary's defaulted `steps` array.
 */
export type WorkflowSummary = Omit<Schemas["WorkflowSummaryOut"], "steps" | "status"> & {
  status: WorkflowStatus;
  steps: WorkflowSummaryStep[];
};

/**
 * Shared header/status projection accepted by task-detail panels.
 *
 * Full detail (`Workflow`) and the compact polled `WorkflowSummary` both
 * satisfy it, so tab badges, chat actions and role state never require the
 * heavy definition payload just to read status/progress/waiting facts.
 */
/** #506/#508: automatic evidence/context remediation read-model fields. */
export interface RemediationReadFields {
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

export interface WorkflowHeaderInput extends RemediationReadFields {
  run_waits?: WorkflowSummary["run_waits"];
  id: string;
  task_id: string;
  status: string;
  steps: ReadonlyArray<{
    step_id?: string;
    title?: string | null;
    role_slug?: string | null;
    status?: string | null;
    cycle_key?: string | null;
    run_id?: string | null;
    recovery_count?: number | null;
    next_retry_at?: string | null;
    failure_reason?: string | null;
  }>;
  done_count?: number | null;
  total_count?: number | null;
  aggregate_status?: string | null;
  waiting_for_human?: boolean | null;
  waiting_reason?: string | null;
  waiting_since?: string | null;
}

/** slices 只读模型（GET /workflows/{wid}/slices）：loops/cycles/slices 三段。 */
type WorkflowSlice = Required<Schemas["WorkflowSliceOut"]>;
type WorkflowCycle = Required<Schemas["WorkflowCycleOut"]>;
type WorkflowLoop = Required<Schemas["WorkflowLoopOut"]>;

export type WorkflowSlices = Omit<
  Schemas["WorkflowSlicesOut"],
  "loops" | "cycles" | "slices"
> & {
  loops: WorkflowLoop[];
  cycles: WorkflowCycle[];
  slices: WorkflowSlice[];
};

/** Cycle Split Plan 提交体（POST /workflows/{wid}/cycle-split-plans）。 */
export interface CycleSplitPlanSubmitBody {
  loop_item_id?: string;
  producer_slice_id?: string;
  plan?: unknown;
  /** 也可直接提交 plan 字段（cycles 等）；location 字段会被后端自动解析。 */
  [key: string]: unknown;
}

/** 获批 Loop Body Logical Step（Split Planner 契约读模型）。 */
export interface SplitPlanContextLogicalStep {
  logical_step_id: string;
  title?: string | null;
  depends_on?: string[];
  role_slug?: string | null;
  verifier_role?: string | null;
}

export interface SplitPlanContextLoop {
  loop_item_id: string;
  step_id?: string | null;
  loop_key?: string | null;
  loop_kind?: string | null;
  cycles_source?: { kind?: string; from_step?: string | null };
  split_plan_producer_step_id?: string | null;
  legacy_cycle_source?: boolean;
  logical_steps?: SplitPlanContextLogicalStep[];
}

export interface SplitPlanContext {
  workflow_id: string;
  task_id: string;
  loops: SplitPlanContextLoop[];
  limits: { max_cycles: number; max_slices: number };
}

/** 发布后的 cycle 行（GET /cycle-split-plans/{id} 的 `cycles`）。 */
export interface CycleSplitPlanCycleRow {
  cycle_id: string;
  workflow_id?: string;
  loop_item_id?: string | null;
  cycle_key: string;
  title?: string | null;
  delivers_json?: string | string[] | null;
  acceptance_json?: string | string[] | null;
  entry_json?: string | string[] | null;
  blocked_by_json?: string | string[] | null;
  role_overrides_json?: string | Record<string, string> | null;
  state?: string | null;
  split_plan_id?: string | null;
  entry_logical_step_id?: string | null;
  created_at?: string | null;
}

/** 物料行（GET /cycle-split-plans/{id} 的 `materials`）。 */
export interface CycleSplitPlanMaterialRow {
  material_id?: string;
  plan_id?: string;
  cycle_id?: string;
  kind?: string | null;
  ref?: string | null;
  digest?: string | null;
  archived_path?: string | null;
  must_read?: number | boolean | null;
  created_at?: string | null;
}

/** 计划行：提交/查询/发布共用。 */
export interface CycleSplitPlanRow {
  plan_id: string;
  workflow_id: string;
  loop_item_id: string;
  producer_slice_id: string;
  plan_hash: string;
  state: string;
  plan_json: string;
  created_by?: string | null;
  created_at?: string | null;
  published_at?: string | null;
  cycles?: CycleSplitPlanCycleRow[];
  materials?: CycleSplitPlanMaterialRow[];
}

/**
 * Canonical Execution read model（#220/#230）。
 *
 * `GET /workflows/{wid}/cycles` 与 `GET /workflows/{wid}/execution-slices`
 * 只暴露 canonical 坐标，不返回任何旧版兼容字段。
 * Working Set / Evidence / Candidate 字段由 #223/#226 落地后补入；
 * 缺省时 Execution UI 显示占位，而不是伪造数据。
 */
export interface ExecutionCycle extends RemediationReadFields {
  cycle_id: string;
  /** 人类可读标签；身份仍以 cycle_id 为准。 */
  cycle_key: string | null;
  loop_item_id: string | null;
  title: string | null;
  state: string;
  status: string;
  slice_count: number;
  done_count: number;
  ever_done_count?: number | null;
  rework_in_progress_count?: number | null;
  rework_round?: number | null;
  rework_in_progress?: boolean | null;
  entry_slice_id: string | null;
  entry_logical_step_id: string | null;
  /** 本 Cycle 的交付物（sub-issue 卡）。 */
  delivers: string[];
  acceptance: string[];
  entry: string[];
  /** Cycle 间阻塞（同 loop 内更早的 cycle_key）。 */
  blocked_by: string[];
  split_plan_id?: string | null;
  /** #223: Working Set 发布版本；未落地时为 null/undefined。 */
  working_set_id?: string | null;
  working_set_version?: number | null;
  /** #226: Evidence / Candidate 状态；未落地时为 null/undefined。 */
  evidence_status?: string | null;
  acceptance_evidence_status?: string | null;
  candidate_version_ref?: string | null;
  candidate_status?: string | null;
}

export interface ExecutionLoopSummary extends RemediationReadFields {
  loop_item_id: string;
  status: string;
  slice_count: number;
  done_count: number;
  ever_done_count?: number | null;
  rework_in_progress_count?: number | null;
  rework_round?: number | null;
  cycle_count: number;
}

export interface ExecutionSummary {
  done_count: number;
  ever_done_count?: number | null;
  total_count: number;
  rework_in_progress_count?: number | null;
  aggregate_status: string;
}

export interface ExecutionCyclesResponse {
  workflow_id: string;
  cycles: ExecutionCycle[];
  loops: ExecutionLoopSummary[];
  summary?: ExecutionSummary;
  total: number;
  limit: number | null;
  offset: number;
}

export interface ExecutionSlice extends RemediationReadFields {
  slice_id: string;
  step_id: string | null;
  logical_step_id: string | null;
  /** 平铺 Slice 为 null；不会为它合成 Cycle。 */
  cycle_id: string | null;
  cycle_key: string | null;
  loop_item_id: string | null;
  is_entry_slice: boolean;
  status: string;
  role_slug: string | null;
  title: string | null;
  slice_kind: string | null;
  slice_index: number | null;
  /** 同 Cycle 内前置 Slice（slice_id）。 */
  depends_on: string[];
  /** Cycle 间阻塞（cycle_key）。 */
  cycle_blocked_by: string[];
  /** #474: derived readiness for pending Slices (never persisted). */
  ready?: boolean;
  blocked_reason?: string | null;
  blocked?: {
    state?: string | null;
    reason?: string | null;
    object_id?: string | null;
    detail?: string | null;
    evidence?: Record<string, unknown> | null;
  } | null;
  /** #474: canonical Slice lifecycle fields. */
  run_id?: string | null;
  lease_id?: string | null;
  recovery_count?: number;
  failure_reason?: string | null;
  next_retry_at?: string | null;
  /** #496: rework observability + monotonic history. */
  rework_in_progress?: boolean | null;
  rework_round?: number | null;
  last_cause?: string | null;
  rework_count?: number | null;
  feedback?: string | null;
  ever_done?: boolean | null;
  /** #223/#226: 可用时展示，缺省为占位。 */
  working_set_id?: string | null;
  working_set_version?: number | null;
  evidence_status?: string | null;
  acceptance_evidence_status?: string | null;
  candidate_version_ref?: string | null;
  candidate_status?: string | null;
}

export interface ExecutionSlicesResponse {
  workflow_id: string;
  slices: ExecutionSlice[];
  summary?: ExecutionSummary;
  total: number;
  limit: number | null;
  offset: number;
}

export interface ExecutionQuery {
  cycle_id?: string;
  slice_id?: string;
  loop_item_id?: string;
  status?: string;
  limit?: number;
  offset?: number;
}

function executionQuery(params?: ExecutionQuery): string {
  if (!params) return "";
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

/** cycle 切片只读行（GET /workflows/{wid}/cycles/{cid}/slices）。 */
export interface CycleSliceRow {
  slice_id: string;
  step_id?: string | null;
  logical_step_id?: string | null;
  cycle_id?: string | null;
  loop_item_id?: string | null;
  slice_index?: number | null;
  is_entry_slice?: number | boolean | null;
  title?: string | null;
  role_slug?: string | null;
  role_binding_source?: string | null;
  depends_on_json?: string | null;
  cycle_blocked_by_json?: string | null;
  status?: string | null;
  run_id?: string | null;
  lease_id?: string | null;
  fence_token?: number | null;
}

/** 任务流程强度：由后端 OpenAPI（WorkflowOut.weight）派生。 */
export type WorkflowWeight = NonNullable<Schemas["WorkflowOut"]["weight"]>;

export type WorkflowMetrics = Required<
  Omit<Schemas["WorkflowMetricsOut"],
    "steps" | "gates" | "decisions" | "waiting" | "evidence" | "tokens">
> & {
  steps: Required<Schemas["WorkflowMetricsStepsOut"]> & {
    by_status: Record<string, number>;
  };
  gates: Required<Schemas["WorkflowMetricsGatesOut"]>;
  decisions: Required<Schemas["WorkflowMetricsDecisionsOut"]>;
  waiting: Required<Schemas["WorkflowMetricsWaitingOut"]>;
  evidence: Required<Schemas["WorkflowMetricsEvidenceOut"]>;
  tokens: Required<Schemas["WorkflowMetricsTokensOut"]>;
};

type WorkflowGraphNode = Required<Schemas["WorkflowGraphNodeOut"]>;

export type WorkflowGraphResponse = Omit<Schemas["WorkflowGraphOut"], "nodes" | "added" | "missing" | "changed"> & {
  nodes?: WorkflowGraphNode[];
  added?: WorkflowGraphNode[];
  missing?: WorkflowGraphNode[];
  changed?: { step_id: string; field: string; planned: unknown; actual: unknown }[];
};

export interface WorkflowDossier {
  workflow: Record<string, unknown>;
  metrics: WorkflowMetrics;
  steps: WorkflowStep[];
  packets: ReviewPacket[];
  planned: WorkflowGraphResponse;
  actual: WorkflowGraphResponse;
  diff: WorkflowGraphResponse;
  event_counts: Record<string, number>;
  digest: string;
  generated_at: string;
};

export type TaskWeightResult = Schemas["TaskWeightOut"];

/** Requested (task authority) vs effective (workflow authority) weight. */
export type TaskWeightAuthorities = Schemas["WeightAuthoritiesOut"];

export type WorkflowHistoryItem = Required<Schemas["WorkflowHistoryOut"]>;

/** Contract 层 Logical Step 行（GET /workflows/{wid}/contract）。 */
export interface WorkflowContractLogicalStep {
  logical_step_id?: string | null;
  title?: string | null;
  meeple_slot?: string | null;
  role_slug?: string | null;
  verifier_role?: string | null;
  role_binding_source?: string | null;
  entry?: string[];
  acceptance?: string[];
}

/** Contract 层 Step 行：Role + binding source，无 cycle。 */
export interface WorkflowContractStep {
  step_id?: string | null;
  title?: string | null;
  meeple_slot?: string | null;
  role_slug?: string | null;
  verifier_role?: string | null;
  role_binding_source?: string | null;
  entry?: string[];
  acceptance?: string[];
  logical_steps?: WorkflowContractLogicalStep[];
  loop_key?: string | null;
}

/** Workflow 契约读模型：Meeple→Role 绑定、approval 状态、Roster 与角色建议门禁。 */
export interface WorkflowContract {
  workflow_id: string;
  task_id: string;
  revision_id?: string;
  revision_no?: number;
  approved_revision_id?: string | null;
  approved_by?: string | null;
  approved_at?: string | null;
  rejection_reason?: string | null;
  revision_status: string;
  /** 当前可编辑的 Meeple→Role 映射。 */
  meeple_role_binding: Record<string, string>;
  /** 冻结 revision 上的映射（未出现过时缺省）。 */
  revision_binding?: Record<string, string>;
  /** 每个 Meeple 的绑定来源；契约层只允许 workflow（cycle 只在 Split Plan）。 */
  binding_sources?: Record<string, string>;
  binding_changed?: boolean;
  roster?: string[];
  role_suggestion_blockers?: RoleSuggestionBlocker[];
  steps: WorkflowContractStep[];
  /** logical = 未展开定义；legacy_expanded = 旧版已展开 revision。 */
  definition_layer?: "logical" | "legacy_expanded" | string;
  legacy_expanded?: boolean;
  /** logical 层必须为 false；legacy 层按实际内容报告。 */
  has_cycles?: boolean;
}

/** 决策权限：由后端 OpenAPI 派生；空字符串表示「按步骤派生」。 */
export type DecisionAuthority = NonNullable<
  Schemas["WorkflowStepOut"]["decision_authority"]
>;

interface ReviewEvidence {
  id: string;
  kind: string;
  ref: string;
  label: string;
  digest?: string | null;
  captured_at?: string | null;
  fresh: boolean;
}

interface ReviewAcceptance {
  id?: string;
  kind?: string;
  criterion: string;
  status: string;
  source?: "engine" | "manual" | string;
  evidence_refs: string[];
}

interface ReviewUpstream {
  step_id: string;
  title?: string | null;
  summary?: string | null;
  decision?: string | null;
}

export interface PacketRecommendation {
  decision?: string;
  actor?: string;
  feedback?: string | null;
  confidence?: number | null;
  triggers?: string[];
  escalated?: boolean;
  at?: string;
}

interface PlanSliceRow {
  id: string;
  title: string;
  scope_paths: string[];
  out_of_scope: string[];
  acceptance: string[];
  brief_refs: string[];
  enabling: boolean;
  enables: string[];
  execute_steps: number;
}

interface PlanCoverageRow {
  acceptance: string;
  index: number;
  status: "covered" | "deferred" | "uncovered";
  source?: "slices" | "workflow" | "deferred" | "acknowledged" | null;
  slices: string[];
  deferred_reason?: string | null;
}

interface PlanManualEstimate {
  total: number;
  manual: number;
  ratio: number;
  threshold: number;
  exceeds_threshold: boolean;
}

interface PlanEnablingSlice {
  slice_id: string;
  title: string;
  enables: string[];
  scope_paths: string[];
  checks: string[];
}

interface PlanNonGoalConflict {
  non_goal: string;
  slice_id: string;
  scope_paths: string[];
}

interface PlanReview {
  brief: { present: boolean; acceptance_count: number; non_goals: string[] };
  slices: PlanSliceRow[];
  coverage: PlanCoverageRow[];
  evidence_coverage_matrix?: import("../../../shared/domain/evidenceCoverage").EvidenceCoverageMatrix | null;
  manual_estimate: PlanManualEstimate;
  enabling: PlanEnablingSlice[];
  non_goal_conflicts: PlanNonGoalConflict[];
  blocking: string[];
}

interface ArtifactFileSpec {
  path: string;
  sha256: string;
}

interface ArtifactSpec {
  branch: string;
  commit?: string | null;
  files: ArtifactFileSpec[];
}

interface ArtifactFileFingerprint {
  path: string;
  expected_sha256: string;
  actual_sha256?: string | null;
  ok: boolean;
}

interface ArtifactVerification {
  ok: boolean;
  status: string;
  canonical_root?: string;
  branch?: string | null;
  commit?: string | null;
  expected_commit?: string | null;
  repo?: string | null;
  files: ArtifactFileFingerprint[];
  errors: string[];
  checked_at?: string | null;
}

interface ArtifactBundle {
  spec?: ArtifactSpec | null;
  verification?: ArtifactVerification | null;
}

export interface ReviewPacketDecision {
  id?: string;
  decider?: string | null;
  decision?: string | null;
  feedback?: string | null;
}

export interface ReviewPacket {
  id: string;
  task_id: string;
  workflow_id: string;
  execution_no: number;
  step_id: string;
  kind: "gate" | "decision";
  revision: number;
  status: "pending_human" | "pending_ai" | "decided" | "superseded";
  authority: DecisionAuthority;
  question: string;
  options: { id?: string; label?: string; decision: string; requires_note?: boolean }[];
  acceptance: ReviewAcceptance[];
  evidence: ReviewEvidence[];
  upstream: ReviewUpstream[];
  risks: string[];
  recommendation: PacketRecommendation;
  plan_review?: PlanReview | null;
  artifact?: ArtifactBundle | null;
  evidence_digest?: string | null;
  sla_seconds?: number | null;
  deadline_at?: string | null;
  created_at: string;
  /** Dossier/archive projection includes the decisions recorded for the packet. */
  decisions?: ReviewPacketDecision[];
}

export interface DecisionRecord {
  id: string;
  packet_id: string;
  step_id: string;
  authority: DecisionAuthority;
  decider_type: string;
  decider: string;
  decision: string;
  feedback?: string | null;
  reasons: string[];
  rework_targets: string[];
  override_reason?: string | null;
  latency_seconds?: number | null;
  created_at: string;
}

export interface StepPacketResponse {
  step: WorkflowStep | null;
  packet: ReviewPacket | null;
  decisions: DecisionRecord[];
  can_decide: {
    human: boolean;
    role: boolean;
    authority: DecisionAuthority;
    stale_evidence: boolean;
  };
}

function normalizeWorkflowSummary(
  raw: Schemas["WorkflowSummaryOut"],
): WorkflowSummary {
  return {
    ...raw,
    status: normalizeWorkflowStatus(raw.status),
    steps: raw.steps ?? [],
  };
}

export const workflowsApi = {
  getTaskWorkflow: (taskId: string, opts?: { signal?: AbortSignal }): Promise<Workflow> =>
    authFetch(`${BASE}/tasks/${taskId}/workflow`, { signal: opts?.signal })
      .then((r) => json<Workflow>(r)),
  /** #448: compact summary polled by the task-detail workflow tab. */
  getTaskWorkflowSummary: async (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<WorkflowSummary> => normalizeWorkflowSummary(
    await callOperation("get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get", {
      path: { tid: taskId },
      signal: opts?.signal,
    }),
  ),
  getWorkflowSummary: async (wid: string): Promise<WorkflowSummary> =>
    normalizeWorkflowSummary(
      await callOperation("get_workflow_summary_api_v1_workflows__wid__summary_get", {
        path: { wid },
      }),
    ),
  getWorkflow: (wid: string, opts?: { signal?: AbortSignal }): Promise<Workflow> =>
    authFetch(`${BASE}/workflows/${wid}`, { signal: opts?.signal })
      .then((r) => json<Workflow>(r)),
  getWorkflowSlices: async (
    wid: string, opts?: { signal?: AbortSignal },
  ): Promise<WorkflowSlices> => {
    const raw = await callOperation("get_slices_api_v1_workflows__wid__slices_get", {
      path: { wid },
      signal: opts?.signal,
    });
    return {
      ...raw,
      loops: (raw.loops ?? []) as WorkflowLoop[],
      cycles: (raw.cycles ?? []) as WorkflowCycle[],
      slices: (raw.slices ?? []) as WorkflowSlice[],
    };
  },
  /** Canonical Execution 层：cycle 分组（#230）。 */
  getExecutionCycles: (
    wid: string, params?: ExecutionQuery, opts?: { signal?: AbortSignal },
  ): Promise<ExecutionCyclesResponse> =>
    authFetch(`${BASE}/workflows/${wid}/cycles${executionQuery(params)}`, {
      signal: opts?.signal,
    }).then((r) => json<ExecutionCyclesResponse>(r)),
  /** Canonical Execution 层：slices（含平铺 slice，cycle_id=null）。 */
  getExecutionSlices: (
    wid: string, params?: ExecutionQuery, opts?: { signal?: AbortSignal },
  ): Promise<ExecutionSlicesResponse> =>
    authFetch(`${BASE}/workflows/${wid}/execution-slices${executionQuery(params)}`, {
      signal: opts?.signal,
    }).then((r) => json<ExecutionSlicesResponse>(r)),
  getWorkflowContract: (
    wid: string, opts?: { signal?: AbortSignal },
  ): Promise<WorkflowContract> =>
    authFetch(`${BASE}/workflows/${wid}/contract`, { signal: opts?.signal })
      .then((r) => json<WorkflowContract>(r)),
  bindWorkflowRoles: (wid: string,
    meepleRoleBinding: Record<string, string>): Promise<WorkflowContract> =>
    req("POST", `/workflows/${wid}/bind-roles`,
      { meeple_role_binding: meepleRoleBinding }).then((r) => json<WorkflowContract>(r)),
  approveWorkflowRevision: (wid: string): Promise<WorkflowContract> =>
    req("POST", `/workflows/${wid}/approve`, {}).then((r) => json<WorkflowContract>(r)),
  rejectWorkflowRevision: (wid: string, reason?: string): Promise<WorkflowContract> =>
    req("POST", `/workflows/${wid}/reject`, { reason }).then((r) => json<WorkflowContract>(r)),
  submitCycleSplitPlan: (wid: string, body: CycleSplitPlanSubmitBody): Promise<CycleSplitPlanRow> =>
    req("POST", `/workflows/${wid}/cycle-split-plans`, body)
      .then((r) => json<CycleSplitPlanRow>(r)),
  listCycleSplitPlans: (wid: string, loopItemId?: string): Promise<{ workflow_id: string; plans: CycleSplitPlanRow[] }> =>
    authFetch(`${BASE}/workflows/${wid}/cycle-split-plans${loopItemId ? `?loop_item_id=${encodeURIComponent(loopItemId)}` : ""}`)
      .then((r) => json<{ workflow_id: string; plans: CycleSplitPlanRow[] }>(r)),
  getSplitPlanContext: (wid: string): Promise<SplitPlanContext> =>
    authFetch(`${BASE}/workflows/${wid}/split-plan-context`)
      .then((r) => json<SplitPlanContext>(r)),
  getCycleSplitPlan: (planId: string): Promise<CycleSplitPlanRow> =>
    authFetch(`${BASE}/cycle-split-plans/${planId}`)
      .then((r) => json<CycleSplitPlanRow>(r)),
  publishCycleSplitPlan: (planId: string): Promise<CycleSplitPlanRow> =>
    req("POST", `/cycle-split-plans/${planId}/publish`, {})
      .then((r) => json<CycleSplitPlanRow>(r)),
  getCycleSlices: (wid: string, cid: string): Promise<{ slices: CycleSliceRow[] }> =>
    authFetch(`${BASE}/workflows/${wid}/cycles/${cid}/slices`)
      .then((r) => json<{ slices: CycleSliceRow[] }>(r)),
  listTaskWorkflows: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<WorkflowHistoryItem[]> =>
    authFetch(`${BASE}/tasks/${taskId}/workflows`, { signal: opts?.signal })
      .then((r) => json<WorkflowHistoryItem[]>(r)),
  getWorkflowMetrics: (wid: string, opts?: { signal?: AbortSignal }): Promise<WorkflowMetrics> =>
    authFetch(`${BASE}/workflows/${wid}/metrics`, { signal: opts?.signal })
      .then((r) => json<WorkflowMetrics>(r)),
  getWorkflowGraph: (
    wid: string, mode: "planned" | "actual" | "diff", opts?: { signal?: AbortSignal },
  ): Promise<WorkflowGraphResponse> =>
    authFetch(`${BASE}/workflows/${wid}/graph?mode=${mode}`, { signal: opts?.signal })
      .then((r) => json<WorkflowGraphResponse>(r)),
  getWorkflowDossier: (wid: string): Promise<WorkflowDossier> =>
    authFetch(`${BASE}/workflows/${wid}/dossier`).then((r) => json<WorkflowDossier>(r)),
  rebuildWorkflowDossier: (wid: string): Promise<WorkflowDossier> =>
    req("POST", `/workflows/${wid}/dossier/rebuild`, {}).then((r) => json<WorkflowDossier>(r)),
  downloadWorkflowDossier: async (wid: string, format: "json" | "md"): Promise<Blob> => {
    const res = await authFetch(`${BASE}/workflows/${wid}/dossier?format=${format}`);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.blob();
  },
  getTaskWorkflowWeight: (taskId: string): Promise<TaskWeightAuthorities> =>
    req("GET", `/tasks/${taskId}/workflow-weight`).then((r) => json<TaskWeightAuthorities>(r)),
  setTaskWorkflowWeight: (taskId: string, weight: WorkflowWeight, reason?: string): Promise<TaskWeightResult> =>
    req("POST", `/tasks/${taskId}/workflow-weight`, { weight, reason }).then((r) => json<TaskWeightResult>(r)),
  clearTaskWorkflowWeight: (taskId: string): Promise<TaskWeightResult> =>
    req("DELETE", `/tasks/${taskId}/workflow-weight`).then((r) => json<TaskWeightResult>(r)),
  restartTaskWorkflow: (taskId: string, reason?: string, note?: string): Promise<Workflow> =>
    req("POST", `/tasks/${taskId}/workflow/restart`, { reason, note }).then((r) => json<Workflow>(r)),
  reviewWorkflowStep: (wid: string, sid: string, approve: boolean, feedback?: string,
    opts?: { rework_targets?: string[]; reasons?: string[]; packet_id?: string; override_reason?: string; acknowledge_stale?: boolean }): Promise<Workflow> =>
    req("POST", `/workflows/${wid}/steps/${sid}/review`, {
      approve, feedback, ...opts,
    }).then((r) => json<Workflow>(r)),
  decideWorkflowStep: (wid: string, sid: string, body: {
    approve: boolean; feedback?: string; packet_id?: string;
    rework_targets?: string[]; reasons?: string[]; override_reason?: string;
    acknowledge_stale?: boolean;
    verdicts?: { id: string; status: string; evidence_refs?: string[] }[];
  }): Promise<Workflow> =>
    req("POST", `/workflows/${wid}/steps/${sid}/decide`, body).then((r) => json<Workflow>(r)),
  escalateWorkflowStep: (wid: string, sid: string, body: {
    reason: string; triggers?: string[]; proposed_decision?: string; proposed_feedback?: string;
  }): Promise<Workflow> =>
    req("POST", `/workflows/${wid}/steps/${sid}/escalate`, body).then((r) => json<Workflow>(r)),
  getStepPacket: (wid: string, sid: string, opts?: { signal?: AbortSignal }): Promise<StepPacketResponse> =>
    authFetch(`${BASE}/workflows/${wid}/steps/${sid}/packet`, { signal: opts?.signal })
      .then((r) => json<StepPacketResponse>(r)),
  refreshStepPacket: (wid: string, sid: string): Promise<{ packet: ReviewPacket; decisions: DecisionRecord[] }> =>
    req("POST", `/workflows/${wid}/steps/${sid}/packet/refresh`, {})
      .then((r) => json<{ packet: ReviewPacket; decisions: DecisionRecord[] }>(r)),
  retryWorkflowStep: (wid: string, sid: string): Promise<Workflow> =>
    req("POST", `/workflows/${wid}/steps/${sid}/retry`, {}).then((r) => json<Workflow>(r)),
};
