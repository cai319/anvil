import { BASE, authFetch, json, req } from "../../../shared/api/http";
import { callOperation } from "../../../shared/api/generatedClient";
import { briefContentOnly } from "../model/briefContent";
import type { Schemas } from "../../../shared/api/http";
import type { Workflow, WorkflowWeight } from "../../workflow/api/workflows";
import type { Run, RunSummary, TimelineEvent, TimelinePage } from "../../roles-runtime/api/runs";
import type { RunStatus } from "../../../generated/statusVocabulary";
import type { BackgroundJob } from "../../../shared/api/jobs";
import type {
  ClarificationCoverage,
  ClarificationLedgerDeltas,
  ClarificationLedgerSummary,
} from "../model/clarifyLedger";

export interface TaskRoleStatusSummary {
  task_id: string;
  workflow: Pick<Workflow, "id" | "status" | "steps"> & {
    done_count?: number;
    total_count?: number;
    aggregate_status?: string;
  } | null;
  run_statuses: Record<string, { status: RunStatus; started_at: string | null }>;
}

export type Task = Required<Schemas["TaskOut"]>;

/** Compact task projection returned by the paginated lobby list (#449). */
export type TaskListItem = Required<Schemas["TaskListItemOut"]>;

export type TaskListPage = Required<Omit<Schemas["TaskListPageOut"], "items">> & {
  items: TaskListItem[];
};

export type TaskListScope = "active" | "history" | "all" | "archived";

export interface TaskListPageParams {
  scope?: TaskListScope;
  status?: string;
  workspace_id?: string;
  parent_id?: string;
  assignee?: string;
  type?: string;
  tag?: string;
  include_archived?: boolean;
  archived_only?: boolean;
  limit?: number;
  cursor?: string | null;
}

export interface TaskDecisionQuestion {
  id?: string;
  text: string;
  options: Array<{ key: string; text: string }>;
  recommend?: string;
  why?: string;
}

/**
 * Slice 级人工决策（GET /tasks/{id}/decisions）。结构由生成的
 * `DecisionRequestOut` 派生；仅把 `questions` 收窄为前端卡片格式。
 */
export type TaskDecision = Omit<Schemas["DecisionRequestOut"], "questions"> & {
  questions: TaskDecisionQuestion[];
};

export type Delegation = Required<Schemas["DelegationOut"]>;

export type TaskChild = Required<Omit<Schemas["TaskChildOut"], "raw">> & {
  raw: Delegation | TaskDispatch;
};

interface TaskChildren {
  items: TaskChild[];
  counts: { total: number; delegation: number; dispatch: number };
}

export type TaskDispatch = Required<Schemas["TaskDispatchOut"]>;

export type TaskLeases = Required<Schemas["TaskLeasesOut"]>;

export interface DeliverableItem {
  id: string;
  /** 稳定身份（= id）；v1.8x canonical 别名。 */
  deliverable_id?: string | null;
  kind: "file" | "artifact" | "url" | "note" | string;
  ref: string;
  title: string;
  description: string;
  source: string;
  step_id?: string | null;
  step_title?: string | null;
  role?: string | null;
  openable: boolean;
  /** 自动聚合 vs 角色显式登记。 */
  origin?: "auto" | "explicit";
  /** 核心交付件 / 过程文件；缺省按 core 处理。 */
  category?: "core" | "process" | null;
  /** 显式挂到 finding 的交付件；任务页会过滤掉。 */
  finding_id?: string | null;
  /** v1.8x 执行坐标；flat 交付件没有 cycle/loop。 */
  workflow_id?: string | null;
  slice_id?: string | null;
  cycle_id?: string | null;
  loop_item_id?: string | null;
  run_id?: string | null;
  created_by?: string | null;
  created_at?: string | null;
  digest?: string | null;
  deliverable_category?: string | null;
}

export interface DeliverableCompleteness {
  task_id: string;
  required: string[];
  covered: Record<string, string[]>;
  missing: string[];
  stale: { ref: string; reason: string }[];
  declared: Record<string, unknown>[];
  complete: boolean;
}

export interface DeliverableEntry {
  path: string;
  size: number;
}

export interface DeliverableEntries {
  task_id: string;
  deliverable_id: string;
  root: string;
  count: number;
  total_bytes: number;
  truncated: boolean;
  entries: DeliverableEntry[];
}

export interface TaskDeliverables {
  task_id: string;
  count: number;
  core_count?: number;
  process_count?: number;
  items: DeliverableItem[];
  by_kind: Record<string, number>;
  by_category?: Record<string, number>;
}

type ClarificationStatus =
  | "none" | "in_progress" | "confirmed" | "skipped" | "stale";
export type ClarificationPlanShape = "flat" | "loop" | "auto";

export interface IntentBrief {
  goal?: string;
  true_intent?: string;
  non_goals?: string[];
  constraints?: string[];
  acceptance?: string[];
  assumptions?: string[];
  /** 只读兼容投影（服务端由问题记录派生；编辑界面只改内容字段）。 */
  open_questions?: string[];
  weight?: WorkflowWeight;
  weight_rationale?: string;
  plan_shape?: ClarificationPlanShape;
  plan_shape_rationale?: string;
  risks?: string[];
  basis_hash?: string;
  confirmed_at?: string;
  confirmed_by?: string;
  question_decisions?: Record<string, unknown>[];
}

export type ClarificationQuestionStatus =
  | "blocking" | "open" | "accepted" | "resolved";

/** Server-owned question lifecycle record from BriefSession. */
export interface ClarificationQuestionRecord {
  id: string;
  task_id?: string;
  text: string;
  raw_text?: string | null;
  dimension?: string | null;
  options?: Array<{ key: string; text: string }>;
  recommend?: string | null;
  why?: string | null;
  status: ClarificationQuestionStatus;
  blocking: boolean;
  proposed_by?: string;
  decided_by?: string | null;
  decided_at?: string | null;
  folded_into?: unknown;
  /** 收束时保留的 human 回答/编辑审计依据。 */
  evidence?: Array<Record<string, unknown>>;
  source?: string | null;
  question_id?: string | null;
  round_id?: string | null;
  ordinal?: number;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface ClarificationQuestions {
  blocking: ClarificationQuestionRecord[];
  open: ClarificationQuestionRecord[];
  accepted: ClarificationQuestionRecord[];
  resolved: ClarificationQuestionRecord[];
}

export interface ClarificationGateReason {
  code: string;
  fields?: string[];
  question_ids?: string[];
}

export interface ClarificationGate {
  can_confirm: boolean;
  reasons: ClarificationGateReason[];
}

export interface ClarificationActionHint {
  kind: string;
  question_ids: string[];
}

export interface ClarificationState {
  task_id: string;
  status: ClarificationStatus;
  version?: number;
  round: number;
  max_rounds: number;
  brief: IntentBrief | null;
  /** BriefContent only (no server-owned question state). */
  content?: IntentBrief | null;
  brief_version: number;
  ready: boolean;
  missing_fields?: string[];
  questions?: ClarificationQuestions;
  gate?: ClarificationGate;
  /** #462 覆盖度结构化投影：可度量性与 strict 过程缺口。 */
  coverage?: ClarificationCoverage | null;
  status_label?: string;
  action_hint?: ClarificationActionHint;
  blocking_open_questions?: string[];
  accepted_open_questions?: string[];
  legacy_open_questions?: string[];
  weight: WorkflowWeight | null;
  weight_source: string | null;
  plan_shape: ClarificationPlanShape | null;
  waiting_for_human: boolean;
  thinking: boolean;
  stale_reason: string | null;
  can_start: boolean;
  has_active_run?: boolean;
  can_retry?: boolean;
  can_confirm: boolean;
  can_skip: boolean;
  can_edit: boolean;
  /** #348 澄清记录轻量汇总；只用于 strict 覆盖警告等确认前投影。 */
  ledger?: ClarificationLedgerSummary | null;
}

export type TaskRoleState = Schemas["TaskRoleStateOut"];

/** 系统执行评分的一个维度（REE-SCORE breakdown）。 */
export interface EvaluationDimension {
  dimension: string;
  weight: number;
  raw: number;
  normalized: number;
  contribution: number;
  evidence?: Record<string, unknown>;
}

export interface EvaluationBreakdown {
  policy_kind?: string;
  policy_version?: string;
  weights?: Record<string, number>;
  dimensions?: EvaluationDimension[];
  insufficient_reasons?: string[];
}

export interface EvaluationStepEvidence {
  step_id?: string | null;
  status?: string | null;
  kind?: string | null;
  rework_count?: number | null;
  tokens?: number | null;
  reviews?: {
    total?: number | null;
    approved?: number | null;
    rejected?: number | null;
  };
  [key: string]: unknown;
}

export interface EvaluationEvidence {
  policy_version?: string;
  workflow_id?: string | null;
  owned_steps?: string[];
  step_evidence?: EvaluationStepEvidence[];
  /** Executor/aggregation review tallies. */
  reviews?: { total?: number; approved?: number; rejected?: number };
  /** Planner-only evidence. */
  planner_evidence?: {
    source?: string | null;
    draft_id?: string | null;
    draft_kind?: string | null;
    revision_count?: number | null;
  } | null;
  plan_steps?: string[];
  downstream_steps?: Array<Record<string, unknown>>;
  tokens?: number | null;
  task_context?: Record<string, unknown>;
  [key: string]: unknown;
}

/** 人工校准摘要（Phase 3）：与系统分分离，done 任务可追加。 */
export interface HumanEvaluationAnnotation {
  id?: string;
  evaluation_id?: string;
  rater?: string;
  kind?: string;
  score?: number | null;
  comment?: string | null;
  supersedes_id?: string | null;
  created_at?: string;
}

/** 人工校准动作与请求体（ticket 09 consumes ticket 08 endpoint）。 */
export type EvaluationAnnotationKind = "accepted" | "adjusted" | "skipped";

export interface EvaluationAnnotationInput {
  kind: EvaluationAnnotationKind;
  /** adjusted 必填，1–5 整数；accepted/skipped 不传。 */
  score?: number;
  /** 可选，≤2000 字。 */
  comment?: string;
  supersedes_id?: string;
}

export interface RoleEvaluation {
  evaluation_id: string;
  role_slug: string;
  completion_key: string;
  completion_status: string;
  policy_kind: string;
  policy_version: string;
  status: string;
  system_score: number | null;
  system_confidence: number;
  low_confidence: boolean;
  insufficient_evidence: boolean;
  breakdown: EvaluationBreakdown;
  evidence: EvaluationEvidence;
  human_annotation?: HumanEvaluationAnnotation | null;
  /** 最新人工分（接受/调整时存在，跳过为 null）。 */
  human_score?: number | null;
  /** human_score - system_score（读模型计算）。 */
  delta?: number | null;
}

export interface TaskEvaluations {
  task_id: string;
  /** 当前进程的计算开关；UI 卡片另受 ROLE_EVALUATION_UI 控制。 */
  enabled: boolean;
  /** 人工终止的任务为 false：终止不是完成，不展示执行评分。 */
  eligible?: boolean;
  count: number;
  evaluations: RoleEvaluation[];
}

export const tasksApi = {
  // tasks
  listTasks: async (params?: {
    workspace_id?: string; include_archived?: boolean; archived_only?: boolean;
    parent_id?: string; status?: string;
  }): Promise<Task[]> => {
    const rows = await callOperation("list_tasks_api_v1_tasks_get", {
      query: {
        workspace_id: params?.workspace_id,
        include_archived: params?.include_archived,
        archived_only: params?.archived_only,
        parent_id: params?.parent_id,
        status: params?.status,
      },
    });
    return rows as Task[];
  },
  /** Cursor-paginated compact task window (#449); legacy listTasks stays compatible. */
  listTasksPage: async (params?: TaskListPageParams): Promise<TaskListPage> => {
    const page = await callOperation("list_tasks_page_api_v1_tasks_page_get", {
      query: {
        scope: params?.scope,
        status: params?.status,
        workspace_id: params?.workspace_id,
        parent_id: params?.parent_id,
        assignee: params?.assignee,
        type: params?.type,
        tag: params?.tag,
        limit: params?.limit,
        cursor: params?.cursor,
        include_archived: params?.include_archived,
        archived_only: params?.archived_only,
      },
    });
    return {
      ...page,
      items: (page.items ?? []) as TaskListItem[],
      next_cursor: page.next_cursor ?? null,
    };
  },
  getTask: async (id: string, opts?: { signal?: AbortSignal }): Promise<Task> =>
    await callOperation("get_task_api_v1_tasks__tid__get", {
      path: { tid: id },
      signal: opts?.signal,
    }) as Task,
  getTaskRoleStates: async (
    id: string,
    opts?: { signal?: AbortSignal; cycleKey?: string | null; sliceId?: string | null },
  ): Promise<{ task_id: string; roles: TaskRoleState[] }> => {
    const state = await callOperation("task_role_states_api_v1_tasks__tid__role_states_get", {
      path: { tid: id },
      query: {
        cycle_key: opts?.cycleKey ?? undefined,
        slice_id: opts?.sliceId ?? undefined,
      },
      signal: opts?.signal,
    });
    return { task_id: state.task_id, roles: state.roles ?? [] };
  },
  /** 只读系统执行评分（REE-READ-1）；closed 任务也可读。 */
  getTaskEvaluations: (
    id: string, opts?: { signal?: AbortSignal },
  ): Promise<TaskEvaluations> =>
    authFetch(`${BASE}/tasks/${id}/evaluations`, { signal: opts?.signal })
      .then((r) => json<TaskEvaluations>(r)),
  /** 可选人工校准（REE-HUMAN / ticket 08）；不覆盖系统分、不改任务状态。 */
  createEvaluationAnnotation: (
    evaluationId: string, body: EvaluationAnnotationInput,
  ): Promise<HumanEvaluationAnnotation> =>
    req("POST",
      `/evaluations/${encodeURIComponent(evaluationId)}/annotations`, body)
      .then((r) => json<HumanEvaluationAnnotation>(r)),
  getTaskRoleStatesBatch: (ids: string[]): Promise<{ tasks: Record<string, TaskRoleState[]> }> =>
    authFetch(`${BASE}/tasks/role-states?task_ids=${encodeURIComponent(ids.join(","))}`)
      .then((r) => json<{ tasks: Record<string, TaskRoleState[]> }>(r)),
  createTask: (title: string, opts?: {
    description?: string; assignees?: string[]; plan_first?: boolean; planner?: string;
    plan_seed?: { template_id: string; version: number; name?: string } | null;
    tags?: string[]; repo?: string | null; workspace_id?: string | null;
    base_branch?: string | null; knowledge_repos?: (string | { repo: string; reason?: string })[];
    issue_board_enabled?: boolean;
  }): Promise<Task> =>
    req("POST", "/tasks", { title, scope_paths: ["**"], ...opts }).then((r) => json<Task>(r)),
  patchTask: (id: string, patch: {
    knowledge_repos?: (string | { repo: string; reason?: string })[];
    tags?: string[];
    issue_board_enabled?: boolean;
    force?: boolean;
  }): Promise<Task> =>
    req("PATCH", `/tasks/${id}`, patch).then((r) => json<Task>(r)),
  listTaskChildren: (parentId: string): Promise<Task[]> =>
    authFetch(`${BASE}/tasks?parent_id=${encodeURIComponent(parentId)}`).then((r) => json<Task[]>(r)),
  listTaskDelegations: (taskId: string, opts?: { signal?: AbortSignal }): Promise<Delegation[]> =>
    authFetch(`${BASE}/tasks/${encodeURIComponent(taskId)}/delegations`, { signal: opts?.signal })
      .then((r) => json<Delegation[]>(r)),
  listTaskChildrenUnified: (taskId: string, opts?: { signal?: AbortSignal }): Promise<TaskChildren> =>
    authFetch(`${BASE}/tasks/${encodeURIComponent(taskId)}/children`, { signal: opts?.signal })
      .then((r) => json<TaskChildren>(r)),
  acceptDelegation: (id: string): Promise<Task> =>
    req("POST", `/tasks/${id}/delegation/accept`, {}).then((r) => json<Task>(r)),
  rejectDelegation: (id: string, feedback: string): Promise<Task> =>
    req("POST", `/tasks/${id}/delegation/reject`, { feedback }).then((r) => json<Task>(r)),
  withdrawDelegation: (id: string, reason?: string): Promise<Task> =>
    req("POST", `/tasks/${id}/delegation/withdraw`, { reason }).then((r) => json<Task>(r)),
  acceptCoveredDelegation: (id: string, reason?: string): Promise<Task> =>
    req("POST", `/tasks/${id}/delegation/accept-covered`, { reason })
      .then((r) => json<Task>(r)),
  listTaskRuns: async (taskId: string, opts?: { signal?: AbortSignal }): Promise<RunSummary[]> =>
    (await callOperation("list_runs_api_v1_runs_get", {
      query: { task_id: taskId },
      signal: opts?.signal,
    })) as RunSummary[],
  getTaskStatusSummaries: (taskIds: string[]): Promise<TaskRoleStatusSummary[]> =>
    authFetch(`${BASE}/tasks/status-summary?task_ids=${encodeURIComponent(taskIds.join(","))}`)
      .then((r) => json<TaskRoleStatusSummary[]>(r)),
  downloadTaskReplayLog: async (taskId: string): Promise<Blob> => {
    const res = await authFetch(`${BASE}/tasks/${taskId}/replay/log`);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.blob();
  },
  getTaskDeliverables: (taskId: string, opts?: { signal?: AbortSignal }): Promise<TaskDeliverables> =>
    authFetch(`${BASE}/tasks/${taskId}/deliverables`, { signal: opts?.signal })
      .then((r) => json<TaskDeliverables>(r)),
  getDeliverableCompleteness: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<DeliverableCompleteness> =>
    authFetch(`${BASE}/tasks/${taskId}/deliverables/completeness`, { signal: opts?.signal })
      .then((r) => json<DeliverableCompleteness>(r)),
  listDeliverableEntries: (
    taskId: string, deliverableId: string, opts?: { signal?: AbortSignal },
  ): Promise<DeliverableEntries> =>
    authFetch(`${BASE}/tasks/${taskId}/deliverables/${encodeURIComponent(deliverableId)}/entries`,
      { signal: opts?.signal })
      .then((r) => json<DeliverableEntries>(r)),
  downloadDeliverableArchive: async (taskId: string, deliverableId: string): Promise<Blob> => {
    const res = await authFetch(
      `${BASE}/tasks/${taskId}/deliverables/${encodeURIComponent(deliverableId)}/archive`);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.blob();
  },
  openDeliverableFile: async (taskId: string, deliverableId: string): Promise<Blob> => {
    const res = await authFetch(
      `${BASE}/tasks/${taskId}/deliverables/${encodeURIComponent(deliverableId)}/file`);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.blob();
  },
  listTaskLeases: (taskId: string, opts?: { signal?: AbortSignal }): Promise<TaskLeases> =>
    authFetch(`${BASE}/tasks/${taskId}/leases`, { signal: opts?.signal })
      .then((r) => json<TaskLeases>(r)),
  reserveTaskPaths: (taskId: string, paths: string[], holder?: string): Promise<TaskLeases> =>
    req("POST", `/tasks/${taskId}/reservations`, { paths, holder }).then((r) => json<TaskLeases>(r)),
  releaseTaskPaths: (taskId: string, paths: string[], holder?: string): Promise<{ released: number }> =>
    req("DELETE", `/tasks/${taskId}/reservations`, { paths, holder }).then((r) => json<{ released: number }>(r)),
  planTask: (id: string): Promise<Run> =>
    req("POST", `/tasks/${id}/plan`).then((r) => json<Run>(r)),
  dispatchTask: (id: string): Promise<{
    mode: "planning" | "clarifying" | "pending_review" | "direct";
    planner?: string; run?: Run; runs?: Run[]; draft_id?: string;
    draft_kind?: "tasks" | "workflow" | "role_suggestion";
    clarification?: ClarificationState;
  }> => req("POST", `/tasks/${id}/dispatch`).then((r) => json(r)),
  getClarification: (taskId: string, opts?: { signal?: AbortSignal }): Promise<ClarificationState> =>
    authFetch(`${BASE}/tasks/${taskId}/clarification`, { signal: opts?.signal })
      .then((r) => json<ClarificationState>(r)),
  /** 只取简报字段 diff，用于简报内高亮；完整记录仍由后端保留。 */
  getClarificationLedger: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<ClarificationLedgerDeltas> =>
    authFetch(`${BASE}/tasks/${taskId}/clarification/ledger`, { signal: opts?.signal })
      .then((r) => json<ClarificationLedgerDeltas>(r)),
  startClarification: (taskId: string, reason?: string): Promise<{
    clarification: ClarificationState; run: Run;
  }> => req("POST", `/tasks/${taskId}/clarification/start`, { reason }).then((r) => json(r)),
  saveClarificationDraft: (
    taskId: string,
    brief: IntentBrief,
    opts?: { expected_version?: number },
  ): Promise<ClarificationState> =>
    req("PUT", `/tasks/${taskId}/clarification/draft`, {
      brief: briefContentOnly(brief),
      ...(opts?.expected_version !== undefined
        ? { expected_version: opts.expected_version } : {}),
    })
      .then((r) => json<ClarificationState>(r)),
  /** 只读校验草稿内容：返回后端同一门控实现计算的权威 BriefState。 */
  validateClarificationDraft: (
    taskId: string,
    brief: IntentBrief,
    opts?: {
      weight?: WorkflowWeight; plan_shape?: ClarificationPlanShape;
      signal?: AbortSignal;
    },
  ): Promise<ClarificationState> =>
    req("POST", `/tasks/${taskId}/clarification/draft/validate`, {
      brief: briefContentOnly(brief),
      weight: opts?.weight,
      plan_shape: opts?.plan_shape,
    }, undefined, { signal: opts?.signal }).then((r) => json<ClarificationState>(r)),
  /** human 只读查看工作区 brief.json；不会自动导入。 */
  previewWorkspaceBrief: (taskId: string): Promise<{
    exists: boolean;
    path: string | null;
    relative_path: string | null;
    brief: IntentBrief | null;
    error: string | null;
  }> => authFetch(`${BASE}/tasks/${taskId}/clarification/workspace-brief`)
    .then((r) => json(r)),
  /** human 查看后导入为草稿；仍需走 confirmClarification 的结构化确认。 */
  importWorkspaceBrief: (taskId: string, brief: IntentBrief): Promise<{
    imported: boolean;
    requires_confirmation: boolean;
    source: string | null;
    clarification: ClarificationState;
  }> => req("POST", `/tasks/${taskId}/clarification/import`, {
    reviewed: true, brief,
  }).then((r) => json(r)),
  /**
   * human 显式接受非阻塞开放问题；返回后端权威 BriefState。
   * ``questionIds`` omitted = accept every open question; an explicit empty
   * array sends ``question_ids: []`` and accepts none.
   */
  acceptClarificationQuestions: (
    taskId: string,
    questionIds?: string[],
    opts?: { expected_version?: number },
  ): Promise<ClarificationState> => {
    const body: Record<string, unknown> = {};
    if (questionIds !== undefined) body.question_ids = questionIds;
    if (opts?.expected_version !== undefined) {
      body.expected_version = opts.expected_version;
    }
    return req("POST", `/tasks/${taskId}/clarification/questions/accept`, body)
      .then((r) => json<ClarificationState>(r));
  },
  /** Cindy 按 id 收束已答复问题；folded_into 指向简报内容字段。 */
  resolveClarificationQuestion: (
    taskId: string,
    questionId: string,
    foldedInto: string | Record<string, unknown>,
    reason?: string,
  ): Promise<ClarificationState> =>
    req("POST", `/tasks/${taskId}/clarification/questions/resolve`,
      { question_id: questionId, folded_into: foldedInto, reason })
      .then((r) => json<ClarificationState>(r)),
  confirmClarification: (taskId: string, body: {
    brief?: IntentBrief;
    weight?: WorkflowWeight;
    plan_shape?: ClarificationPlanShape;
    accept_open?: boolean;
    accept_open_question_ids?: string[];
    expected_version?: number;
    reason?: string;
  }): Promise<{ clarification: ClarificationState; run: Run }> =>
    req("POST", `/tasks/${taskId}/clarification/confirm`, body).then((r) => json(r)),
  skipClarification: (
    taskId: string,
    reason?: string,
    opts?: { expected_version?: number },
  ): Promise<{
    clarification: ClarificationState; run: Run;
  }> => req("POST", `/tasks/${taskId}/clarification/skip`, {
    reason,
    ...(opts?.expected_version !== undefined
      ? { expected_version: opts.expected_version } : {}),
  }).then((r) => json(r)),
  updateClarificationBrief: (
    taskId: string,
    brief: IntentBrief,
    reason?: string,
    opts?: { expected_version?: number },
  ): Promise<ClarificationState> =>
    req("PUT", `/tasks/${taskId}/clarification/brief`, {
      brief: briefContentOnly(brief),
      reason,
      ...(opts?.expected_version !== undefined
        ? { expected_version: opts.expected_version } : {}),
    })
      .then((r) => json<ClarificationState>(r)),
  assignRoles: (id: string, roles: string[]): Promise<Task> =>
    req("POST", `/tasks/${id}/assign`, { roles }).then((r) => json<Task>(r)),
  assignTask: (id: string, assignee: string): Promise<Task> =>
    req("PATCH", `/tasks/${id}`, { assignee }).then((r) => json<Task>(r)),
  claimTask: (id: string, role: string): Promise<Task> =>
    req("POST", `/tasks/${id}/claim`, {}, role).then((r) => json<Task>(r)),
  unclaimTask: (id: string): Promise<Task> =>
    req("POST", `/tasks/${id}/unclaim`, {}).then((r) => json<Task>(r)),
  submitTask: (id: string, opts?: { force_terminate_workflow?: boolean }): Promise<Task> =>
    req("POST", `/tasks/${id}/submit`, { summary: "web submit", ...opts })
      .then((r) => json<Task>(r)),
  reviewTask: (
    id: string,
    approve: boolean,
    opts?: {
      feedback?: string;
      target_slice_id?: string;
      target_step_id?: string;
    },
  ): Promise<Task> => {
    const body: Record<string, unknown> = { approve };
    // Keep an explicit (even empty) feedback value; only omit when the caller
    // did not send a feedback field at all.
    if (opts?.feedback !== undefined) body.feedback = opts.feedback;
    if (opts?.target_slice_id) body.target_slice_id = opts.target_slice_id;
    if (opts?.target_step_id) body.target_step_id = opts.target_step_id;
    return req("POST", `/tasks/${id}/review`, body).then((r) => json<Task>(r));
  },
  getTaskTimeline: async (
    id: string,
    opts?: {
      limit?: number;
      cursor?: string | null;
      after_id?: string | null;
      signal?: AbortSignal;
    },
  ): Promise<TimelinePage> => {
    const page = await callOperation("task_timeline_api_v1_tasks__tid__timeline_get", {
      path: { tid: id },
      query: {
        limit: opts?.limit,
        cursor: opts?.cursor,
        after_id: opts?.after_id,
      },
      signal: opts?.signal,
    });
    return {
      ...page,
      next_cursor: page.next_cursor ?? null,
    };
  },
  /** Replay/export pages that need the complete timeline must walk cursors. */
  getAllTaskTimeline: async (id: string, pageSize = 200, signal?: AbortSignal): Promise<TimelineEvent[]> => {
    const pages: TimelineEvent[][] = [];
    const seen = new Set<string>();
    let cursor: string | null = null;
    while (true) {
      signal?.throwIfAborted();
      const page = await tasksApi.getTaskTimeline(id, { limit: pageSize, cursor, signal });
      signal?.throwIfAborted();
      pages.push(page.items);
      if (!page.has_more) break;
      if (!page.items.length || !page.next_cursor || seen.has(page.next_cursor)) {
        throw new Error("任务回放时间线游标未前进");
      }
      cursor = page.next_cursor;
      seen.add(cursor);
    }
    const out: TimelineEvent[] = [];
    for (const page of pages.reverse()) out.push(...page);
    return out;
  },
  commentTask: (id: string, body: string, role?: string): Promise<Task> =>
    req("POST", `/tasks/${id}/comment`, { body }, role).then((r) => json<Task>(r)),
  /**
   * One mention message for one or more recipients. A single recipient keeps
   * the legacy ``target`` field; multiple recipients send one ``mentions``
   * request instead of looping per recipient on the client.
   */
  mentionTask: (id: string, target: string | string[], message: string,
                role?: string, extra?: {
                  /** #349：逐题结构化回答；未知题号由后端标 unlinked。 */
                  answers?: Array<{
                    question_id?: string;
                    option?: string;
                    text?: string;
                  }>;
                  /** 本轮补充说明，不摊派到某一题（记录为 unlinked）。 */
                  free_text?: string;
                  /** v1.86.1：精确答复的请求 id（时间线/收件箱提供）。 */
                  request_id?: string;
                }): Promise<Task> => {
    const targets = Array.isArray(target) ? target : [target];
    const extras = {
      ...(extra?.answers ? { answers: extra.answers } : {}),
      ...(extra?.free_text ? { free_text: extra.free_text } : {}),
      ...(extra?.request_id ? { request_id: extra.request_id } : {}),
    };
    const body = targets.length > 1
      ? { mentions: targets, message, ...extras }
      : { target: targets[0], message, ...extras };
    return req("POST", `/tasks/${id}/mention`, body, role)
      .then((r) => json<Task>(r));
  },
  listTaskDecisions: (id: string, opts?: { signal?: AbortSignal }): Promise<TaskDecision[]> =>
    authFetch(`${BASE}/tasks/${id}/decisions`, { signal: opts?.signal })
      .then((r) => json<TaskDecision[]>(r)),
  answerDecision: (
    id: string,
    target: string,
    decisionId: string,
    message: string,
    answer?: unknown,
  ): Promise<Task> =>
    req("POST", `/tasks/${id}/mention`, {
      target, message, reply_to: decisionId,
      ...(answer === undefined ? {} : { answer }),
    }).then((r) => json<Task>(r)),
  createDispatch: (
    id: string,
    payload: {
      target_role: string;
      message: string;
      title?: string;
      acceptance?: string[];
      scope_paths?: string[];
      cycle_key?: string | null;
      context_mode?: "auto" | "reuse" | "switch" | "dispatch";
      force?: boolean;
    },
    role?: string,
  ): Promise<{ task: Task; run: Run; dispatch: TaskDispatch; reused: boolean }> =>
    req("POST", `/tasks/${id}/dispatches`, payload, role)
      .then((r) => json<{ task: Task; run: Run; dispatch: TaskDispatch; reused: boolean }>(r)),
  listDispatches: (id: string, opts?: { signal?: AbortSignal }): Promise<TaskDispatch[]> =>
    authFetch(`${BASE}/tasks/${id}/dispatches`, { signal: opts?.signal })
      .then((r) => json<TaskDispatch[]>(r)),

  // tasks（补齐 cancel/reopen）
  cancelTask: (id: string): Promise<Task> => req("POST", `/tasks/${id}/cancel`, {}).then((r) => json<Task>(r)),
  reopenTask: (id: string): Promise<Task> => req("POST", `/tasks/${id}/reopen`, {}).then((r) => json<Task>(r)),
  archiveTask: (id: string): Promise<Task> =>
    req("POST", `/tasks/${id}/archive`, {}).then((r) => json<Task>(r)),
  unarchiveTask: (id: string): Promise<Task> =>
    req("POST", `/tasks/${id}/unarchive`, {}).then((r) => json<Task>(r)),
  archiveCompletedTasks: (workspaceId?: string): Promise<Task[]> => {
    const qs = workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : "";
    return req("POST", `/tasks/archive-completed${qs}`, {}).then((r) => json<Task[]>(r));
  },
  /** Delete the task synchronously in DB, returning the cleanup job handle. */
  deleteTask: (id: string, force = false): Promise<BackgroundJob> => {
    const params = new URLSearchParams({ async: "true" });
    if (force) params.set("force", "true");
    return req("DELETE", `/tasks/${id}?${params.toString()}`)
      .then((r) => json<BackgroundJob>(r));
  },
};
