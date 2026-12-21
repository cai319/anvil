import { BASE, authFetch, json, req } from "../../../shared/api/http";

/**
 * 模板 Meeple slot（字段 `slots`）。
 *
 * 模板层属于 Meeple；Role 是工作流层的具体 `role_slug`，
 * 由 `meeple_role_binding` 最终绑定。
 */
export interface TemplateRoleSlot {
  /** 模板内的稳定 key，例如 role_tester。 */
  key: string;
  label: string;
  /** 模板内 Meeple 标识（`role_` 前缀的来源）。 */
  role?: string;
  /** 默认建议角色；最终绑定由工作流层 `meeple_role_binding` 决定。 */
  defaultRole?: string | null;
  description?: string;
  /** 兼容旧模板：不再作为新模板的主要配置方式。 */
  suggested_roles?: string[];
}

/** 步骤级 loop body 里的一个 Logical Step（legacy v1 画布的 loop 展示）。 */
export interface TemplateStepLogical {
  id: string;
  title?: string;
  /** 模板内 Meeple 引用；保存时编译回具体 role。 */
  meeple_slot: string;
  kind?: string;
  instructions?: string;
  entry?: string[];
  acceptance?: string[];
  /** 简报验收覆盖：序号或原文；保存回草案时必须保留。 */
  brief_refs?: (string | number)[];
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
  /** 模板内 Meeple 引用。 */
  meeple_slot: string;
  kind?: "task" | "decision" | "plan_slices";
  /** 步骤级 loop；旧模板没有该字段时继续使用顶层 `loop`。 */
  loop?: TemplateStepLoop;
  depends_on?: string[];
  instructions?: string;
  entry?: string[];
  acceptance?: string[];
  gate?: boolean;
  reviewer_meeple?: string | null;
  contract?: string | null;
  on_reject?: string[];
  max_rework?: number;
  /** 简报验收覆盖：序号或原文；保存回草案时必须保留。 */
  brief_refs?: (string | number)[];
  subagent_hint?: boolean;
}

export interface TemplateLoopPhase {
  /** 模板内 Meeple 引用。 */
  meeple_slot: string;
  title?: string;
  instructions?: string;
  entry?: string[];
  acceptance?: string[];
  max_rework?: number;
  brief_refs?: (string | number)[];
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
  /** 模板 Meeple 列表。 */
  slots: TemplateRoleSlot[];
  steps: TemplateStep[];
  loop?: TemplateLoop | null;
  feedback_rules?: string[];
  verification?: { cell: string; method: string; verifier_slot?: string }[];
  /** 草案根级简报延期声明；编辑草案时原样保留。 */
  deferred?: { acceptance?: string; ref?: string; reason?: string }[];
  /** 人类明确知会覆盖缺口；编辑草案时原样保留。 */
  brief_coverage_acknowledged?: boolean;
}

/** Read-only graph projection of historical v1 definitions. Never sent to the server. */
export function previewLegacyTemplate(raw: Record<string, unknown>): WorkflowTemplateDefinition {
  type OldPhase = Omit<TemplateLoopPhase, "meeple_slot"> & { role_slot: string };
  type OldStep = OldPhase & {
    id: string; title: string; reviewer_slot?: string | null;
    loop?: { body: (OldPhase & { id: string })[] };
  };
  const legacy = raw as {
    role_slots?: (TemplateRoleSlot & { bound_role?: string | null })[];
    steps?: OldStep[];
    loop?: { from: string } & Record<string, OldPhase>;
  };
  const phase = <T extends OldPhase>({ role_slot, ...rest }: T) => ({
    ...rest, meeple_slot: role_slot,
  });
  let loop: TemplateLoop | undefined;
  if (legacy.loop) {
    loop = { from: legacy.loop.from };
    for (const key of ["scope", "execute", "verify", "fix", "verify2", "decide"] as const) {
      if (legacy.loop[key]) loop[key] = phase(legacy.loop[key]);
    }
  }
  return {
    slots: (legacy.role_slots || []).map(({ bound_role, ...slot }) => ({
      ...slot, defaultRole: bound_role,
    })),
    steps: (legacy.steps || []).map(({ reviewer_slot, loop: stepLoop, ...step }) => ({
      ...phase(step),
      reviewer_meeple: reviewer_slot,
      ...(stepLoop ? { loop: { ...stepLoop, body: (stepLoop.body || []).map(phase) } } : {}),
    })),
    loop,
    verification: raw.verification as WorkflowTemplateDefinition["verification"],
    feedback_rules: raw.feedback_rules as string[],
  };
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
  definition: Record<string, unknown>;
  origin_definition?: Record<string, unknown> | null;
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
  /** true 表示旧版槽位模板；编辑器按图形模型统一展示。 */
  legacy?: boolean;
  /** 转换后返回的提示（不静默丢弃无法转换的内容）。 */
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
  validateWorkflowTemplate: (id: string, body: Record<string, unknown> = {}): Promise<{ issues: TemplateValidationIssue[] }> =>
    req("POST", `/workflow-templates/${id}/validate`, body).then((r) => json(r)),
  migrateWorkflowTemplate: (id: string, revision?: number): Promise<WorkflowTemplate> =>
    req("POST", `/workflow-templates/${id}/migrate-v2`, { base_revision: revision })
      .then((r) => json<WorkflowTemplate>(r)),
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
  ): Promise<WorkflowTemplate> =>
    req("POST", "/workflow-templates/import", {
      source_kind: sourceKind, source_id: sourceId, name,
      schema_version: 2,
    }).then((r) => json<WorkflowTemplate>(r)),
  setPlanSeed: (taskId: string, templateId: string, version: number): Promise<Record<string, unknown>> =>
    req("POST", `/tasks/${taskId}/plan-seed`, { template_id: templateId, version }).then((r) => json(r)),
  clearPlanSeed: (taskId: string): Promise<void> =>
    req("DELETE", `/tasks/${taskId}/plan-seed`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
};
