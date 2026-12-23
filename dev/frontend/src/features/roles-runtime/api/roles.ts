import { BASE, authFetch, json, req } from "../../../shared/api/http";
import { jobsApi } from "../../../shared/api/jobs";
import type { Schemas } from "../../../shared/api/http";
import type { Run } from "./runs";
import { invalidateQuery } from "../../../shared/data/queryCache";
import { callOperation } from "../../../shared/api/generatedClient";

export type Role = Schemas["RoleOut"];

export interface RoleVersion {
  version: number;
  display_name: string;
  source: string;
  created_at: string;
  kind?: "evolution" | "config" | string;
  status?: string;
  content_hash?: string | null;
  space_manifest_hash?: string | null;
  charter_digest?: string | null;
  eval_run_id?: string | null;
  integrity_status?: string | null;
  note?: string | null;
  eval?: { verdict: string; run_id: string } | null;
}

export interface RolePublishPointer {
  version: number;
  manifest_digest: string;
  published_at: string;
  published_by?: string | null;
}

export interface RoleDraft {
  version: number;
  source: string;
  created_at: string;
  content_hash?: string | null;
}

export interface RolePublishResult {
  role: string;
  version: number;
  manifest_digest: string;
  previous_version: number | null;
  created: boolean;
  published_at: string;
  published_by?: string | null;
}

export interface RoleVersionDiff {
  role: string;
  current: { version: number; manifest_digest: string } | null;
  target_version: number;
  target_kind: string;
  target_source: string;
  target_created_at: string;
  will_create_published: boolean;
  files: Array<{
    path: string;
    status: "added" | "modified" | "unchanged";
    target_sha256: string;
    current_sha256: string | null;
  }>;
  retrieval:
    | { total: number; notes: number; lessons: number; truncated: boolean }
    | { will_index_on_publish: true };
  tools_snapshot: boolean;
  will_capture: boolean;
  charter_changed: boolean;
  manifest_hash: string;
}

export interface RsiStatusCycle {
  cycle_id: string;
  started_at?: string | null;
  run_id?: string | null;
  run_status?: string | null;
  failure_class?: string | null;
  preempted_at?: string | null;
  ingested_at?: string | null;
  outcome?: string | null;
  knowledge_cards: number;
  candidates: number;
  recovered_from_status?: string | null;
  errors: string[];
}

export interface RsiStatus {
  role: string;
  enabled: boolean;
  role_enabled: boolean;
  health: "ok" | "degraded" | "idle" | "disabled" | "role_disabled" | string;
  counts: {
    started: number;
    ingested: number;
    run_failed: number;
    no_change: number;
    knowledge_cards: number;
    candidates: number;
    pending: number;
  };
  latest_ingest?: Record<string, unknown> | null;
  last_error?: {
    at?: string | null;
    outcome?: string | null;
    run_id?: string | null;
    cycle_id?: string | null;
    errors: string[];
  } | null;
  active_reflection?: { id: string; status: string; started_at?: string | null } | null;
  last_deferred?: { ts?: string; payload?: Record<string, unknown> } | null;
  cycles: RsiStatusCycle[];
  observations: { count: number; latest_at?: string | null; triggers: string[] };
  performance?: {
    version?: number | null;
    tasks?: number;
    runs?: number;
    success_rate?: number;
    review_reject_rate?: number;
    rework_rate?: number;
    rework_step_rate?: number;
    steps?: { total?: number; approved?: number };
    first_pass_yield?: number;
    tokens?: number;
  };
  evaluation?: {
    suite_id?: string;
    suite_ready?: boolean;
    suite_counts?: { held_in?: number; held_out?: number } | null;
    queued_evals?: number;
    blocked_candidates?: number;
    unverified_applied?: number;
    hitl_requires_promote?: boolean;
  };
  next_due: { due: boolean; reason: string; observations: number };
}

export interface RsiCandidate {
  id: string;
  role_slug: string;
  status: string;
  tier: string;
  cycle_id?: string | null;
  base_version?: number | null;
  eval_id?: string | null;
  eval?: {
    id: string;
    verdict: string;
    status: string;
    held_in?: Record<string, unknown>;
    held_out?: Record<string, unknown>;
    cost?: Record<string, unknown>;
    reason?: string | null;
  } | null;
  edits?: Array<Record<string, unknown>>;
  created_at: string;
  updated_at?: string | null;
}

export type SubagentRecord = Required<Schemas["SubagentRecordOut"]>;

export type RoleRuntimeStatus = Required<Schemas["RoleRuntimeStatusOut"]>;

/** 只读执行评分聚合（REE-READ-2）：不含逐任务评论或跨角色数据。 */
export interface RoleEvaluationScore {
  n: number;
  scored: number;
  mean: number | null;
  median: number | null;
  distribution: Record<string, number>;
  insufficient: number;
  low_confidence: number;
}

export interface RoleEvaluationTrendPoint {
  period: string;
  n: number;
  mean: number | null;
}

export interface RoleEvaluationHumanOverride {
  annotated: number;
  accepted: number;
  adjusted: number;
  skipped: number;
  override_rate: number;
  mean_human_score: number | null;
  mean_delta: number | null;
}

export interface RoleEvaluationAggregate extends RoleEvaluationScore {
  role_slug: string;
  enabled: boolean;
  ui_enabled: boolean;
  since: string | null;
  until: string | null;
  insufficient_sample: boolean;
  by_policy_kind: Record<string, RoleEvaluationScore>;
  trend: RoleEvaluationTrendPoint[];
  human_override: RoleEvaluationHumanOverride | null;
}

export interface RoleSuggestionBlocker {
  draft_id: string;
  status: "pending" | "approved";
  apply_mode: "create_bind" | "authorize";
  requested_assignees: string[];
  missing_roles?: string[];
  unbound_roles?: string[];
  reason: "pending_role_suggestion" | "authorization_not_consumed";
  planner?: string | null;
  created_at: string;
}

export interface RoleSuggestionOutcome {
  draft_id: string;
  task_id?: string;
  apply_mode: "create_bind" | "authorize";
  action: "created_and_bound" | "bound_existing" | "authorized";
  authorized?: string[];
  created: string[];
  bound: string[];
  already_bound: string[];
  needs_creation: string[];
  needs_planner: string[];
  already_satisfied: boolean;
  planner?: string | null;
  wake: "pending" | "started" | "skipped" | "failed" | "not_needed";
  wake_reason?: string | null;
  run_id?: string | null;
  warning?: string | null;
}

/** onboarding 助理（Cindy）是系统默认角色，不参与任务成员选择。 */
export function isOnboardingRole(r: Role): boolean {
  return (r.definition as Record<string, unknown> | undefined)?.kind === "onboarding";
}

export const rolesApi = {
  // roles
  listRoles: (opts?: { includeDeleted?: boolean; signal?: AbortSignal }): Promise<Role[]> =>
    callOperation("list_roles_api_v1_roles_get", {
      query: { include_deleted: opts?.includeDeleted },
      signal: opts?.signal,
    }),
  getRole: (slug: string): Promise<Role> => authFetch(`${BASE}/roles/${slug}`).then((r) => json<Role>(r)),
  getEffectiveConfig: (slug: string): Promise<Record<string, unknown>> =>
    authFetch(`${BASE}/roles/${slug}/effective-config`).then((r) => json(r)),
  getRoleCatalog: (slug: string): Promise<{ skills: string[]; mcp: string[] }> =>
    authFetch(`${BASE}/roles/${slug}/catalog`).then((r) => json(r)),
  updateRoleCatalog: (slug: string, skills: string[], mcp: string[]): Promise<{ skills: string[]; mcp: string[] }> =>
    req("PUT", `/roles/${slug}/catalog`, { skills, mcp }).then((r) => json(r)),
  generateRole: (slug: string, brief: string): Promise<{ working_mode?: string; skill_description?: string; responsibilities?: string[]; system_prompt?: string }> =>
    req("POST", `/roles/${slug}/generate`, { brief, async: true })
      .then((r) => jobsApi.resolveAsyncResponse(r)),
  updateRoleTools: (slug: string, body: Record<string, unknown>): Promise<Record<string, unknown>> =>
    req("PUT", `/roles/${slug}/tools`, body).then((r) => json(r)),
  getRoleProfile: (slug: string): Promise<{ system_prompt: string; responsibilities: string[] }> =>
    authFetch(`${BASE}/roles/${slug}/profile`).then((r) => json(r)),
  updateRoleProfile: (slug: string, system_prompt: string, responsibilities: string[]): Promise<{ system_prompt: string; responsibilities: string[] }> =>
    req("PUT", `/roles/${slug}/profile`, { system_prompt, responsibilities }).then((r) => json(r)),
  createRole: (slug: string, displayName: string, runtimeId?: string, avatar?: string | null): Promise<Role> =>
    req("POST", "/roles", {
      slug,
      display_name: displayName,
      avatar: avatar ?? undefined,
      runtime: runtimeId ? { id: runtimeId } : {},
      workspace: { home: `agents/${slug}/`, repos: [] },
      tools: {},
      concurrency: {},
    }).then((r) => json<Role>(r)),
  updateRoleAvatar: (slug: string, avatar: string | null): Promise<Role> =>
    req("PUT", `/roles/${slug}/avatar`, { avatar }).then((r) => json<Role>(r)),
  updateRoleRuntime: (slug: string, runtimeId: string, effort?: string, model?: string): Promise<Role> =>
    req("PUT", `/roles/${slug}/runtime`, { id: runtimeId, effort, model }).then((r) => json<Role>(r)),
  getRoleRuntime: (slug: string): Promise<RoleRuntimeStatus> =>
    authFetch(`${BASE}/roles/${slug}/runtime`).then((r) => json<RoleRuntimeStatus>(r)),
  listRoleRuntimes: (opts?: { signal?: AbortSignal }): Promise<RoleRuntimeStatus[]> =>
    callOperation("list_role_runtimes_api_v1_roles_runtime_get", {
      signal: opts?.signal,
    }).then((rows) => rows as RoleRuntimeStatus[]),
  listRoleSubagents: (slug: string, status?: string): Promise<SubagentRecord[]> => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return authFetch(`${BASE}/roles/${encodeURIComponent(slug)}/subagents${qs}`)
      .then((r) => json<SubagentRecord[]>(r));
  },
  listRunSubagents: (runId: string, opts?: { signal?: AbortSignal }): Promise<SubagentRecord[]> =>
    authFetch(`${BASE}/runs/${encodeURIComponent(runId)}/subagents`, { signal: opts?.signal })
      .then((r) => json<SubagentRecord[]>(r)),
  resetRoleSession: (slug: string): Promise<{ slug: string; reset: string }> =>
    req("POST", `/roles/${slug}/session-reset`, {}).then((r) => json(r)),
  deleteRole: (slug: string): Promise<void> => {
    return req("DELETE", `/roles/${slug}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    });
  },
  autoCreateRole: (brief: string, runtimeId?: string, avatar?: string | null): Promise<Role> =>
    req("POST", "/roles/auto", {
      brief,
      runtime_id: runtimeId || undefined,
      avatar: avatar ?? undefined,
    }).then((r) => json<Role>(r)),

  // role extras
  getRoleHome: (slug: string): Promise<{ slug: string; home_path: string; files: string[] }> =>
    authFetch(`${BASE}/roles/${slug}/home`).then((r) => json(r)),
  getRoleVersions: (slug: string, kind?: string): Promise<RoleVersion[]> => {
    const qs = kind ? `?kind=${encodeURIComponent(kind)}` : "";
    return authFetch(`${BASE}/roles/${slug}/versions${qs}`).then((r) => json(r));
  },
  getRoleVersionsPage: (slug: string, params: {
    kind?: string; status?: string; source?: string; limit?: number; offset?: number;
  }): Promise<{ items: RoleVersion[]; total: number; limit: number; offset: number }> => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params.limit ?? 50));
    qs.set("offset", String(params.offset ?? 0));
    for (const key of ["kind", "status", "source"] as const) {
      if (params[key]) qs.set(key, params[key]!);
    }
    return authFetch(`${BASE}/roles/${slug}/versions?${qs.toString()}`).then((r) => json(r));
  },
  rollbackRole: (slug: string, version: number): Promise<Role> =>
    req("POST", `/roles/${slug}/rollback/${version}`, {}).then((r) => json(r)),
  restoreRoleConfig: (slug: string, version: number, dryRun = false): Promise<{
    role: string; version: number; dry_run: boolean; restored_files: string[];
    tools_restored: boolean; warnings: string[];
  }> => req("POST", `/roles/${slug}/versions/${version}/restore-config?dry_run=${dryRun ? "true" : "false"}`, {})
    .then((r) => json(r)),
  switchRoleVersion: (slug: string, version: number, restoreCharter = false): Promise<Record<string, unknown>> =>
    req("POST", `/roles/${slug}/versions/${version}/switch${restoreCharter ? "?restore_charter=true" : ""}`)
      .then((r) => json(r)),
  getRoleVersionSummary: (slug: string): Promise<Record<string, unknown>> =>
    authFetch(`${BASE}/roles/${slug}/versions/summary`).then((r) => json(r)),
  // Omit expectedVersion to let the server read the pointer at publish entry;
  // pass it to make a stale/concurrent publish conflict (409).
  publishRole: (slug: string, expectedVersion?: number | null): Promise<RolePublishResult> => {
    const body = expectedVersion === undefined ? {} : { expected_version: expectedVersion };
    return req("POST", `/roles/${slug}/publish`, body)
      .then((r) => json<RolePublishResult>(r));
  },
  getRoleVersionDiff: (slug: string, version: number): Promise<RoleVersionDiff> =>
    authFetch(`${BASE}/roles/${slug}/versions/${version}/diff`).then((r) => json(r)),
  ensureRoleBaseline: (slug: string): Promise<RoleVersion> =>
    req("POST", `/roles/${slug}/versions/baseline`, {}).then((r) => json(r)),
  setRoleRsiEnabled: (slug: string, enabled: boolean): Promise<{ slug: string; rsi: { enabled: boolean } }> =>
    req("PUT", `/roles/${slug}/rsi`, { enabled }).then((r) => json(r)),
  getRoleWorkingSet: (slug: string): Promise<{
    base_version: number | null; count: number; hash: string;
    cards: { path: string; sha256: string; human_modified: boolean }[];
  }> => authFetch(`${BASE}/roles/${slug}/working-set`).then((r) => json(r)),
  purgeRoleVersions: (slug: string, versions: number[], dryRun: boolean): Promise<{
    dry_run: boolean; deleted: number[]; skipped: { version: number; reason: string }[];
  }> => req("POST", `/roles/${slug}/versions/purge`, { versions, dry_run: dryRun })
    .then((r) => json(r)),
  dedupeConfigVersions: (slug: string, dryRun = true): Promise<{
    dry_run: boolean; deleted: number[]; skipped: { version: number; reason: string }[];
    kept: number[]; duplicate_groups: number; candidates: number;
  }> => req("POST", `/roles/${slug}/versions/dedupe-config?dry_run=${dryRun ? "true" : "false"}`, {})
    .then((r) => json(r)),
  getVersionPerformance: (slug: string, version: number, signal: AbortSignal) =>
    callOperation("version_performance_api_v1_roles__slug__versions__version__performance_get",
      { path: { slug, version }, signal }) as Promise<NonNullable<RsiStatus["performance"]>>,
  getRsiStatus: (slug: string): Promise<RsiStatus> =>
    authFetch(`${BASE}/rsi/roles/${slug}/status`).then((r) => json<RsiStatus>(r)),
  listRsiCandidates: (slug: string, status?: string): Promise<{ items: RsiCandidate[] }> => {
    const qs = new URLSearchParams({ role: slug });
    if (status) qs.set("status", status);
    return authFetch(`${BASE}/rsi/candidates?${qs.toString()}`).then((r) => json(r));
  },
  evaluateRsiCandidate: (slug: string, payload: {
    suite_id: string; candidate_id?: string; candidate_version?: number;
    baseline_version?: number;
  }): Promise<{ run_id: string; status: string; candidate_version: number; baseline_version: number }> =>
    req("POST", `/rsi/roles/${slug}/evaluations`, payload).then((r) => json(r)),
  approveRsiCandidate: (candidateId: string): Promise<Record<string, unknown>> =>
    req("POST", `/rsi/candidates/${candidateId}/approve`, {}).then((r) => json(r)),
  rejectRsiCandidate: (candidateId: string, note = ""): Promise<Record<string, unknown>> =>
    req("POST", `/rsi/candidates/${candidateId}/reject?note=${encodeURIComponent(note)}`, {})
      .then((r) => json(r)),
  exportRoleVersion: async (slug: string, version: number): Promise<Blob> => {
    const res = await authFetch(`${BASE}/roles/${slug}/versions/${version}/export`);
    if (!res.ok) await json(res);
    return res.blob();
  },
  previewRoleImport: (file: File): Promise<Record<string, unknown>> => {
    const fd = new FormData();
    fd.append("file", file);
    return authFetch(`${BASE}/roles/import/preview`, { method: "POST", body: fd }).then((r) => json(r));
  },
  importRole: (file: File, mode: string, slug?: string, allowCharterChange = false): Promise<Record<string, unknown>> => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("mode", mode);
    if (slug) fd.append("slug", slug);
    fd.append("allow_charter_change", allowCharterChange ? "true" : "false");
    return authFetch(`${BASE}/roles/import`, { method: "POST", body: fd })
      .then((r) => json<Record<string, unknown>>(r))
      .then((result) => {
        // This upload bypasses `req()`, so invalidate the roles cache explicitly.
        invalidateQuery("roles");
        return result;
      });
  },
  getRoleHomeFile: (slug: string, path: string): Promise<{ path: string; content: string }> =>
    authFetch(`${BASE}/roles/${slug}/home/file?path=${encodeURIComponent(path)}`).then((r) => json(r)),
  getRoleMetrics: (slug: string): Promise<{
    runs: number; tasks_total: number; tasks_done: number;
    input_tokens: number; output_tokens: number; total_tokens: number;
    today_total_tokens: number;
  }> => authFetch(`${BASE}/roles/${slug}/metrics`).then((r) => json(r)),
  getRoleEvaluations: (slug: string, params?: {
    since?: string; until?: string;
  }): Promise<RoleEvaluationAggregate> => {
    const qs = new URLSearchParams();
    if (params?.since) qs.set("since", params.since);
    if (params?.until) qs.set("until", params.until);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/roles/${encodeURIComponent(slug)}/evaluations${suffix}`)
      .then((r) => json<RoleEvaluationAggregate>(r));
  },
  sendRoleMessage: (slug: string, message: string): Promise<Run> =>
    req("POST", `/roles/${slug}/message`, { message }).then((r) => json(r)),
};
