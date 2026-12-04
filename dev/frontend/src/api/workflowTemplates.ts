import { BASE, authFetch, json, req } from "./http";

/**
 * Legacy v1 Meeple slot（旧字段 `role_slots`）。
 *
 * 模板层属于 Meeple；canonical v2 用 `meeple_key` / `meeple_slot` / `default_role`。
 * Role 是工作流层的具体 `role_slug`，由 `meeple_role_binding` 最终绑定。
 */
export interface TemplateRoleSlot {
  /** Legacy v1 key，例如 role_tester；v2 对应 `meeple_key`。 */
  key: string;
  label: string;
  /** Legacy v1 Meeple 标识（`role_` 前缀的来源）；新模型使用 `meeple_key`。 */
  role?: string;
  /** Legacy v1 默认建议（等同 v2 `default_role`）；最终绑定由工作流层 `meeple_role_binding` 决定。 */
  bound_role?: string | null;
  description?: string;
  /** 兼容旧模板：不再作为新模板的主要配置方式。 */
  suggested_roles?: string[];
}

/** 步骤级 loop body 里的一个 Logical Step（legacy v1 画布的 loop 展示）。 */
export interface TemplateStepLogical {
  id: string;
  title?: string;
  /** Legacy v1 Meeple 引用；保存时编译回具体 role。 */
  role_slot: string;
  kind?: string;
  instructions?: string;
  entry?: string[];
  acceptance?: string[];
  subagent_hint?: boolean;
  [key: string]: unknown;
}

/** concrete workflow 的 step-level loop，作为 v1 步骤的可选扩展字段保留。 */
export interface TemplateStepLoop {
  kind?: string;
  /** 整轮迭代（cycle 级）的入口准则；与 body 每个 Logical Step 的 entry 不同层。 */
  entry?: string[];
  /** 整轮迭代（cycle 级）的出口准则；与 body 每个 Logical Step 的 acceptance 不同层。 */
  acceptance?: string[];
  cycles?: Record<string, unknown>;
  body: TemplateStepLogical[];
  [key: string]: unknown;
}

export interface TemplateStep {
  id: string;
  title: string;
  /** Legacy v1 Meeple 引用；canonical v2 字段为 `meeple_slot`。 */
  role_slot: string;
  kind?: "task" | "decision" | "plan_slices";
  /** 步骤级 loop；旧模板没有该字段时继续使用顶层 `loop`。 */
  loop?: TemplateStepLoop;
  depends_on?: string[];
  instructions?: string;
  entry?: string[];
  acceptance?: string[];
  gate?: boolean;
  reviewer_slot?: string | null;
  contract?: string | null;
  on_reject?: string[];
  max_rework?: number;
  subagent_hint?: boolean;
}

export interface TemplateLoopPhase {
  /** Legacy v1 Meeple 引用；canonical v2 字段为 `meeple_slot`。 */
  role_slot: string;
  title?: string;
  instructions?: string;
  entry?: string[];
  acceptance?: string[];
  max_rework?: number;
  subagent_hint?: boolean;
}

interface TemplateLoop {
  from: string;
  scope?: TemplateLoopPhase;
  execute?: TemplateLoopPhase;
  verify?: TemplateLoopPhase;
  fix?: TemplateLoopPhase;
  verify2?: TemplateLoopPhase;
  decide?: TemplateLoopPhase;
}

export interface WorkflowTemplateDefinition {
  schema_version?: number;
  /** Legacy v1 Meeple 列表；canonical v2 为 `meeple_slots`。 */
  role_slots: TemplateRoleSlot[];
  steps: TemplateStep[];
  loop?: TemplateLoop | null;
  feedback_rules?: string[];
  verification?: { cell: string; method: string; verifier_slot?: string }[];
}

/**
 * Template v2（#228）：模板只含 Meeple 与 Logical Step，不写具体 Role，
 * 也不含 cycle 实例。运行时 cycle 由后续 Split Plan 产生。
 */
export interface TemplateMeeple {
  meeple_key: string;
  label: string;
  description?: string;
  /** Canonical default Meeple->Role binding used when no explicit mapping. */
  default_role?: string | null;
  /** Legacy read-only alias for `default_role`. */
  bound_role?: string | null;
  suggested_roles?: string[];
}

export type TemplateStepKind = "flat" | "loop" | "split_plan" | "decision";
export type TemplateLogicalStepKind = "task" | "decision";
export type TemplateLoopKind = "delivery" | "verification" | "integration" | "refactor";
export type TemplateDecisionAuthority = "" | "ai" | "human" | "joint";
export type TemplateRiskLevel = "normal" | "high" | "critical";
export type DecisionOptionDecision = "approve" | "reject" | "escalate";

export interface TemplateDecisionOption {
  decision: DecisionOptionDecision;
  label?: string;
  requires_note?: boolean;
}

/** Decision / gate metadata shared by steps and logical steps (#273). */
export interface TemplateDecisionFields {
  gate?: boolean;
  on_reject?: string[];
  max_rework?: number;
  decision_authority?: TemplateDecisionAuthority;
  risk_level?: TemplateRiskLevel;
  reversible?: boolean;
  decision_question?: string;
  decision_options?: TemplateDecisionOption[];
  escalate?: string[];
  evidence_required?: boolean;
}

export interface TemplateLogicalStep extends TemplateDecisionFields {
  logical_step_id: string;
  kind?: TemplateLogicalStepKind;
  title?: string;
  instructions?: string;
  meeple_slot?: string;
  reviewer_meeple?: string | null;
  verifier_meeple?: string | null;
  entry?: string[];
  acceptance?: string[];
  depends_on?: string[];
  subagent_hint?: boolean;
}

export interface TemplateLoopV2 {
  loop_key: string;
  loop_kind: TemplateLoopKind;
  criteria?: { entry?: string[]; acceptance?: string[] };
  body: TemplateLogicalStep[];
}

export interface TemplateStepV2 extends TemplateDecisionFields {
  step_id: string;
  kind?: TemplateStepKind;
  title?: string;
  instructions?: string;
  meeple_slot?: string;
  entry?: string[];
  acceptance?: string[];
  depends_on?: string[];
  split_plan_producer_step_id?: string;
  loop?: TemplateLoopV2;
  verifier_meeple?: string | null;
  reviewer_meeple?: string | null;
  subagent_hint?: boolean;
}

export interface WorkflowTemplateDefinitionV2 {
  schema_version: 2;
  meeple_slots: TemplateMeeple[];
  steps: TemplateStepV2[];
}

export interface TemplateValidationIssue {
  severity: "error" | "warning";
  code: string;
  message: string;
  node_id?: string | null;
  slot_key?: string | null;
}

interface WorkflowTemplateVersion {
  template_id: string;
  version: number;
  state: "draft" | "published";
  name: string;
  description: string;
  tags: string[];
  definition: WorkflowTemplateDefinition;
  origin_definition?: WorkflowTemplateDefinition | null;
  layout: Record<string, { x: number; y: number }>;
  validation: TemplateValidationIssue[];
  revision: number;
  based_on_version?: number | null;
  created_at: string;
  published_at?: string | null;
}

export interface WorkflowTemplate {
  id: string;
  name: string;
  description: string;
  tags: string[];
  use_mode: "seed" | "manual" | "both";
  status: "active" | "archived";
  source_kind: string;
  source_ref: Record<string, unknown>;
  draft_version?: number | null;
  published_version?: number | null;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
  has_draft?: boolean;
  has_published?: boolean;
  /** 当前 draft（优先）或 published 的 schema_version；列表徽标用。 */
  schema_version?: number | null;
  /** true 表示 v1 legacy 模板；列表/编辑器只读并可显式迁移到 v2。 */
  legacy?: boolean;
  /** 迁移到 v2 后返回的提示（不静默丢弃无法转换的内容）。 */
  migration_warnings?: string[];
  migration_issues?: TemplateValidationIssue[];
  usage_count?: number;
  active_workflow_count?: number;
  active_seed_count?: number;
  draft?: WorkflowTemplateVersion | null;
  published?: WorkflowTemplateVersion | null;
  versions?: { version: number; state: string; revision: number; created_at: string; published_at?: string | null }[];
  warnings?: string[];
}

export const workflowTemplatesApi = {
  // workflow templates
  listWorkflowTemplates: (q?: string, status?: string): Promise<WorkflowTemplate[]> => {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (status) params.set("status", status);
    const qs = params.toString();
    return authFetch(`${BASE}/workflow-templates${qs ? `?${qs}` : ""}`)
      .then((r) => json<WorkflowTemplate[]>(r));
  },
  getWorkflowTemplate: (id: string): Promise<WorkflowTemplate> =>
    authFetch(`${BASE}/workflow-templates/${id}`).then((r) => json<WorkflowTemplate>(r)),
  createWorkflowTemplate: (body: Record<string, unknown>): Promise<WorkflowTemplate> =>
    req("POST", "/workflow-templates", body).then((r) => json<WorkflowTemplate>(r)),
  saveWorkflowTemplateDraft: (id: string, body: Record<string, unknown>): Promise<WorkflowTemplate> =>
    req("PUT", `/workflow-templates/${id}/draft`, body).then((r) => json<WorkflowTemplate>(r)),
  /** 显式把 v1 legacy 模板迁移为 v2 草稿；失败时服务端保持 v1 原样。 */
  migrateWorkflowTemplateToV2: (id: string, baseRevision?: number): Promise<WorkflowTemplate> =>
    req("POST", `/workflow-templates/${id}/migrate-v2`, {
      base_revision: baseRevision,
    }).then((r) => json<WorkflowTemplate>(r)),
  validateWorkflowTemplate: (id: string, body: Record<string, unknown> = {}): Promise<{ issues: TemplateValidationIssue[] }> =>
    req("POST", `/workflow-templates/${id}/validate`, body).then((r) => json(r)),
  publishWorkflowTemplate: (id: string, changeNote?: string): Promise<WorkflowTemplate> =>
    req("POST", `/workflow-templates/${id}/publish`, { change_note: changeNote }).then((r) => json<WorkflowTemplate>(r)),
  archiveWorkflowTemplate: (id: string): Promise<WorkflowTemplate> =>
    req("POST", `/workflow-templates/${id}/archive`, {}).then((r) => json<WorkflowTemplate>(r)),
  deleteWorkflowTemplate: (id: string): Promise<void> =>
    req("DELETE", `/workflow-templates/${id}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
  getWorkflowTemplateVersion: (id: string, version: number): Promise<WorkflowTemplateVersion> =>
    authFetch(`${BASE}/workflow-templates/${id}/versions/${version}`)
      .then((r) => json<WorkflowTemplateVersion>(r)),
  rollbackWorkflowTemplate: (id: string, version: number): Promise<WorkflowTemplate> =>
    req("POST", `/workflow-templates/${id}/rollback`, { version }).then((r) => json<WorkflowTemplate>(r)),
  duplicateWorkflowTemplate: (id: string, name?: string): Promise<WorkflowTemplate> =>
    req("POST", `/workflow-templates/${id}/duplicate`, { name }).then((r) => json<WorkflowTemplate>(r)),
  listTemplateImportSources: (): Promise<{
    workflows: { id: string; task_id: string; task_title: string; status: string }[];
    drafts: { id: string; source_task: string | null; task_title?: string | null; goal: string; created_at: string }[];
    sops: { name: string; steps: string[] }[];
  }> => authFetch(`${BASE}/workflow-templates/import-sources`).then((r) => json(r)),
  importWorkflowTemplate: (
    sourceKind: "workflow" | "draft", sourceId: string, name?: string,
    schemaVersion: 1 | 2 = 2,
  ): Promise<WorkflowTemplate> =>
    req("POST", "/workflow-templates/import", {
      source_kind: sourceKind, source_id: sourceId, name,
      schema_version: schemaVersion,
    }).then((r) => json<WorkflowTemplate>(r)),
  setPlanSeed: (taskId: string, templateId: string, version: number): Promise<Record<string, unknown>> =>
    req("POST", `/tasks/${taskId}/plan-seed`, { template_id: templateId, version }).then((r) => json(r)),
  clearPlanSeed: (taskId: string): Promise<void> =>
    req("DELETE", `/tasks/${taskId}/plan-seed`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
};
