import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";
import type { Task } from "../../tasks/api/tasks";

export type KnowledgeRepoBinding = Schemas["KnowledgeRepoBindingOut"];

export interface KnowledgeRepoProfile {
  repo: string;
  key: string;
  description?: string;
  top_tags?: string[];
  counts?: Record<string, number>;
  aliases?: string[];
}

export interface KnowledgeRepoScope {
  mode: "multi" | "legacy" | "shared" | "any";
  repos: string[] | null;
  repo: string | null;
}

export type KnowledgeKind = Schemas["TaskKnowledgeOut"]["kind"];
export type KnowledgeAuthority = Schemas["WorkspaceKnowledgeOut"]["authority"];
export type KnowledgeStatus = Schemas["WorkspaceKnowledgeOut"]["status"];

type QualityDimensions = Required<Schemas["QualityDimensionsOut"]>;

export type QualityReport = Required<
  Omit<Schemas["QualityReportOut"], "dimensions">
> & {
  dimensions: QualityDimensions;
  grade: "A" | "B" | "C" | "D" | string;
};

/** 主题知识库注册表条目（管理页）。 */
export interface TopicRepo {
  id: string;
  display_name: string;
  description: string;
  status: "active" | "merged" | "archived";
  merged_into?: string | null;
  locked: number | boolean;
  auto_created: number | boolean;
  needs_review: number | boolean;
  created_by?: string | null;
  source_task_id?: string | null;
  created_at: string;
  updated_at: string;
  counts: Record<string, number>;
  card_count: number;
  pending: number;
  aliases: string[];
  task_count: number;
}

/** 主题知识库卡片（文件真相在 data/knowledge-repos/<repo>/）。 */
export interface RepoCard {
  id: string;
  repo_id: string;
  repo: string;
  kind: string;
  authority: KnowledgeAuthority;
  status: KnowledgeStatus;
  title: string;
  tldr: string;
  body_md: string;
  fields: Record<string, unknown>;
  tags: string[];
  source_task_id: string | null;
  source_step_id: string | null;
  source_role: string | null;
  source_event: string | null;
  provenance?: Record<string, unknown>;
  completeness?: number;
  quality?: QualityReport;
  legacy?: boolean;
  confidence: number;
  content_hash?: string | null;
  version: number;
  approved_at: string | null;
  approved_by: string | null;
  expires_at: string | null;
  review_at: string | null;
  conflicts: string[];
  hit_count?: number;
  last_hit_at?: string | null;
  created_at: string;
  updated_at: string;
}

export type WorkspaceKnowledge = Required<
  Omit<Schemas["WorkspaceKnowledgeOut"], "quality">
> & {
  quality?: QualityReport | null;
};

export interface KnowledgeCardCheck {
  errors: string[];
  warnings: string[];
  completeness: number;
}

interface KnowledgeReviewItem {
  card: WorkspaceKnowledge;
  reasons: string[];
  freshness: number;
}

export interface KnowledgeReview {
  items: KnowledgeReviewItem[];
  counts: Record<string, number>;
  total: number;
}

export type TaskKnowledge = Required<
  Omit<Schemas["TaskKnowledgeOut"], "quality">
> & {
  quality?: QualityReport | null;
};

interface KnowledgePage<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface RoleKnowledgeIndex {
  role_slug: string;
  task_id: string | null;
  role_counts: Record<string, number>;
  task_counts: Record<string, number>;
  recent: {
    id: string; path: string; kind: string; repo: string | null;
    repo_id?: string | null; repo_display?: string | null;
    title?: string | null; tldr?: string | null;
    content?: string | null; fields?: Record<string, unknown>;
    ready?: boolean | null; submission_errors?: string[];
    completion?: KnowledgeCompletion | null;
    updated_at: string | null; hit_count?: number; last_hit_at?: string | null;
  }[];
  total_role: number;
  total_task: number;
}

interface ChannelKnowledgeStats {
  workspace_id: string;
  workspace_name: string;
  approved: number;
  used: number;
  hits: number;
  zero_hit: number;
  proposed: number;
  tasks: number;
  hit_rate: number;
  avg_hits_per_card: number;
  hits_per_task: number;
}

export interface KnowledgeStats {
  channels: ChannelKnowledgeStats[];
  totals: {
    approved: number;
    used: number;
    hits: number;
    zero_hit: number;
    proposed: number;
    expired: number;
    review_due: number;
    conflicts: number;
    hit_rate: number;
    avg_hits_per_card: number;
  };
  task_knowledge: {
    active: number;
    tasks_with_knowledge: number;
    tasks_total: number;
    coverage: number;
    hits: number;
    used: number;
    zero_hit: number;
    hit_rate: number;
  };
  lessons: {
    pending: number;
    approved: number;
    hits: number;
    used: number;
    zero_hit: number;
    hit_rate: number;
  };
  role_knowledge: {
    notes_total: number;
    roles_with_notes: number;
    hits: number;
    used: number;
    zero_hit: number;
    hit_rate: number;
    usage_tracked: boolean;
  };
  generated_at: string;
  note: string;
}

export interface KnowledgeHit {
  id: string;
  path: string;
  kind: string;
  scope: string;
  task_id: string | null;
  repo: string | null;
  repo_id?: string | null;
  repo_display?: string | null;
  module?: string | null;
  tags: string[];
  title?: string;
  tldr?: string;
  fields?: Record<string, unknown>;
  content?: string;
  ready?: boolean | null;
  submission_errors?: string[];
  completion?: KnowledgeCompletion | null;
  snippet: string;
  updated_at?: string | null;
  created_at?: string | null;
  confidence?: number;
  hit_count?: number;
  last_hit_at?: string | null;
}

export interface KnowledgeCompletion {
  job_id?: string | null;
  state: "queued" | "running" | "completed" | "failed" | string;
  active: boolean;
  ready?: boolean | null;
  role_slug?: string | null;
  run_id?: string | null;
  wake_request_id?: number | null;
  updated_at?: string | null;
  completed_at?: string | null;
  /** 无补全任务记录、但历史知识已满足入库标准时推断为已完成。 */
  inferred?: boolean;
}

export const knowledgeApi = {
  getTaskKnowledgeRepos: (id: string): Promise<{
    task_id: string;
    locked: boolean;
    state: Task["knowledge_binding_state"] | null;
    repos: KnowledgeRepoBinding[];
    scope: KnowledgeRepoScope;
  }> => authFetch(`${BASE}/tasks/${id}/knowledge-repos`).then((r) => json(r)),
  reautoTaskKnowledgeRepos: (id: string): Promise<{
    task_id: string; locked: boolean; state: string | null;
    repos: KnowledgeRepoBinding[]; scope: KnowledgeRepoScope;
  }> => req("POST", `/tasks/${id}/knowledge-repos/auto`).then((r) => json(r)),
  acceptTaskKnowledgeRepo: (id: string, repo: string): Promise<unknown> =>
    req("POST", `/tasks/${id}/knowledge-repos/${encodeURIComponent(repo)}/accept`).then((r) => json(r)),
  dismissTaskKnowledgeRepo: (id: string, repo: string): Promise<unknown> =>
    req("POST", `/tasks/${id}/knowledge-repos/${encodeURIComponent(repo)}/dismiss`).then((r) => json(r)),
  listKnowledgeRepos: (): Promise<{ repos: KnowledgeRepoProfile[]; total: number; enabled: boolean }> =>
    authFetch(`${BASE}/knowledge/repos`).then((r) => json(r)),
  listTopicRepos: (status = "active"): Promise<{ repos: TopicRepo[] }> =>
    authFetch(`${BASE}/knowledge/topic-repos?status=${encodeURIComponent(status)}`)
      .then((r) => json(r)),
  createTopicRepo: (body: { repo: string; description?: string }): Promise<TopicRepo> =>
    req("POST", "/knowledge/repos", body).then((r) => json<TopicRepo>(r)),
  renameTopicRepo: (repo: string, newName: string): Promise<TopicRepo> =>
    req("POST", `/knowledge/repos/${encodeURIComponent(repo)}/rename`,
      { new_name: newName }).then((r) => json<TopicRepo>(r)),
  mergeTopicRepo: (repo: string, target: string): Promise<unknown> =>
    req("POST", `/knowledge/repos/${encodeURIComponent(repo)}/merge`,
      { target }).then((r) => json(r)),
  lockTopicRepo: (repo: string, locked: boolean): Promise<TopicRepo> =>
    req("POST", `/knowledge/repos/${encodeURIComponent(repo)}/lock`,
      { locked }).then((r) => json<TopicRepo>(r)),
  listRepoCards: (params?: {
    repo?: string; status?: string; q?: string; limit?: number;
  }): Promise<{ cards: RepoCard[] }> => {
    if (params?.repo) {
      const qs = new URLSearchParams();
      if (params.status) qs.set("status", params.status);
      if (params.q) qs.set("q", params.q);
      if (params.limit) qs.set("limit", String(params.limit));
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      return authFetch(`${BASE}/knowledge/repos/${encodeURIComponent(params.repo)}/cards${suffix}`)
        .then((r) => json<RepoCard[]>(r).then((cards) => ({ cards })));
    }
    const qs = new URLSearchParams();
    qs.set("status", params?.status ?? "all");
    if (params?.q) qs.set("q", params.q);
    if (params?.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/knowledge/repo-cards${suffix}`).then((r) => json(r));
  },
  getKnowledgeQualitySummary: (repo?: string): Promise<{
    repos: {
      repo_id: string; repo: string; total: number; approved: number;
      proposed: number; rejected: number; legacy: number; duplicates: number;
      review_due: number; avg_score: number;
      coverage: { use_when: number; expected_effect: number; evidence: number };
      approved_coverage?: { use_when: number; expected_effect: number; evidence: number };
      missing: Record<string, number>; kind_counts: Record<string, number>;
      feedback: Record<string, number>;
    }[];
    totals: Record<string, unknown>;
    generated_at: string;
  }> => {
    const suffix = repo ? `?repo=${encodeURIComponent(repo)}` : "";
    return authFetch(`${BASE}/knowledge/quality/summary${suffix}`).then((r) => json(r));
  },
  updateRepoCard: (cardId: string, patch: {
    title?: string; tldr?: string; fields?: Record<string, unknown>;
    tags?: string[]; authority?: string; review_at?: string | null;
    expires_at?: string | null; expected_version?: number;
  }): Promise<RepoCard> =>
    req("PATCH", `/knowledge/repo-cards/${encodeURIComponent(cardId)}`, patch)
      .then((r) => json<RepoCard>(r)),
  cleanRepoCard: (cardId: string, body: {
    dry_run: boolean; runtime_id?: string | null;
    cleaned?: Record<string, unknown>;
  }): Promise<Record<string, unknown>> =>
    req("POST", `/knowledge/repo-cards/${encodeURIComponent(cardId)}/clean`, body)
      .then((r) => json(r)),
  updateTaskKnowledge: (taskId: string, cardId: string, patch: {
    title?: string; tldr?: string; fields?: Record<string, unknown>;
    tags?: string[]; review_at?: string | null; expected_version?: number;
  }): Promise<TaskKnowledge> =>
    req("PATCH", `/tasks/${encodeURIComponent(taskId)}/knowledge/${encodeURIComponent(cardId)}`, patch)
      .then((r) => json<TaskKnowledge>(r)),
  feedbackRepoCard: (cardId: string, body: {
    signal: "applied" | "helpful" | "unhelpful" | "no_effect";
    note?: string; task_id?: string; run_id?: string;
  }): Promise<unknown> =>
    req("POST", `/knowledge/repo-cards/${encodeURIComponent(cardId)}/feedback`, body)
      .then((r) => json(r)),
  reviewCandidates: (repo?: string, limit = 50): Promise<{ cards: RepoCard[] }> => {
    const qs = new URLSearchParams();
    if (repo) qs.set("repo", repo);
    qs.set("limit", String(limit));
    return authFetch(`${BASE}/knowledge/review-candidates?${qs.toString()}`)
      .then((r) => json(r));
  },
  reviewRepoCard: (cardId: string, action: "keep" | "deprecate" | "refresh"): Promise<RepoCard> =>
    req("POST", `/knowledge/repo-cards/${encodeURIComponent(cardId)}/review`, { action })
      .then((r) => json<RepoCard>(r)),
  approveRepoCard: (cardId: string): Promise<RepoCard> =>
    req("POST", `/knowledge/repo-cards/${encodeURIComponent(cardId)}/approve`, {})
      .then((r) => json<RepoCard>(r)),
  rejectRepoCard: (cardId: string): Promise<RepoCard> =>
    req("POST", `/knowledge/repo-cards/${encodeURIComponent(cardId)}/reject`, {})
      .then((r) => json<RepoCard>(r)),
  repoCardToChannel: (cardId: string, workspaceId: string): Promise<unknown> =>
    req("POST", `/knowledge/repo-cards/${encodeURIComponent(cardId)}/to-channel`,
      { workspace_id: workspaceId }).then((r) => json(r)),
  repoCardToShared: (cardId: string): Promise<unknown> =>
    req("POST", `/knowledge/repo-cards/${encodeURIComponent(cardId)}/to-shared`, {})
      .then((r) => json(r)),
  approveTaskKnowledge: (taskId: string, cardId: string): Promise<TaskKnowledge> =>
    req("POST", `/tasks/${encodeURIComponent(taskId)}/knowledge/${encodeURIComponent(cardId)}/approve`, {})
      .then((r) => json<TaskKnowledge>(r)),
  promoteTaskKnowledge: (taskId: string, cardId: string, repo: string): Promise<unknown> =>
    req("POST", `/tasks/${encodeURIComponent(taskId)}/knowledge/${encodeURIComponent(cardId)}/promote`,
      { repo }).then((r) => json(r)),
  explainTaskKnowledge: (taskId: string, role?: string): Promise<unknown> => {
    const suffix = role ? `?role=${encodeURIComponent(role)}` : "";
    return authFetch(`${BASE}/tasks/${encodeURIComponent(taskId)}/knowledge/explain${suffix}`)
      .then((r) => json(r));
  },
  suggestKnowledgeRepos: (body: {
    title: string; description?: string; tags?: string[]; repo?: string | null;
    workspace_id?: string | null; task_id?: string | null; limit?: number;
  }): Promise<{ candidates: (KnowledgeRepoProfile & { score: number; confidence: number; reason: string })[] }> =>
    req("POST", "/knowledge/repos/suggest", body).then((r) => json(r)),

  // workspace knowledge
  listWorkspaceKnowledge: (wsId: string, params?: { status?: string; kind?: string }): Promise<WorkspaceKnowledge[]> => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.kind) qs.set("kind", params.kind);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/workspaces/${wsId}/knowledge${suffix}`).then((r) => json<WorkspaceKnowledge[]>(r));
  },
  createWorkspaceKnowledge: (wsId: string, body: {
    title: string; tldr: string; kind: string; authority?: string;
    fields: Record<string, unknown>; tags?: string[]; source_task_id?: string | null;
    source_subtask_id?: string | null; owner?: string; review_at?: string | null;
    expires_at?: string | null; related?: string[]; supersedes_id?: string | null;
  }): Promise<WorkspaceKnowledge> =>
    req("POST", `/workspaces/${wsId}/knowledge`, body).then((r) => json<WorkspaceKnowledge>(r)),
  updateWorkspaceKnowledge: (wsId: string, kid: string, body: Record<string, unknown> & {
    expected_version?: number;
  }): Promise<WorkspaceKnowledge> =>
    req("PATCH", `/workspaces/${wsId}/knowledge/${kid}`, body).then((r) => json<WorkspaceKnowledge>(r)),
  approveWorkspaceKnowledge: (wsId: string, kid: string, expectedVersion?: number): Promise<WorkspaceKnowledge> =>
    req("POST", `/workspaces/${wsId}/knowledge/${kid}/approve`, { expected_version: expectedVersion }).then((r) => json<WorkspaceKnowledge>(r)),
  rejectWorkspaceKnowledge: (wsId: string, kid: string, expectedVersion?: number): Promise<WorkspaceKnowledge> =>
    req("POST", `/workspaces/${wsId}/knowledge/${kid}/reject`, { expected_version: expectedVersion }).then((r) => json<WorkspaceKnowledge>(r)),
  deleteWorkspaceKnowledge: (wsId: string, kid: string): Promise<void> =>
    req("DELETE", `/workspaces/${wsId}/knowledge/${kid}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
  validateKnowledgeCard: (body: {
    kind: string; fields: Record<string, unknown>; for_approval?: boolean;
    title?: string; tldr?: string; body_md?: string; authority?: string;
    review_at?: string | null; expires_at?: string | null;
  }): Promise<KnowledgeCardCheck & { quality?: QualityReport }> =>
    req("POST", "/knowledge/card/validate", body).then((r) => json<KnowledgeCardCheck>(r)),
  reviewWorkspaceKnowledge: (wsId: string): Promise<KnowledgeReview> =>
    authFetch(`${BASE}/workspaces/${wsId}/knowledge/review`).then((r) => json<KnowledgeReview>(r)),
  resolveWorkspaceKnowledgeConflicts: (wsId: string, kid: string): Promise<WorkspaceKnowledge> =>
    req("POST", `/workspaces/${wsId}/knowledge/${kid}/resolve-conflicts`, {})
      .then((r) => json<WorkspaceKnowledge>(r)),
  harvestWorkspaceKnowledge: (wsId: string, taskId: string): Promise<WorkspaceKnowledge> =>
    req("POST", `/workspaces/${wsId}/knowledge/harvest`, { task_id: taskId }).then((r) => json<WorkspaceKnowledge>(r)),
  listTaskKnowledge: (taskId: string, includeSubtasks = false, deep = false): Promise<TaskKnowledge[]> => {
    const qs = new URLSearchParams();
    if (includeSubtasks || deep) qs.set("include_subtasks", "true");
    if (deep) qs.set("deep", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/tasks/${taskId}/knowledge${suffix}`).then((r) => json<TaskKnowledge[]>(r));
  },
  createTaskKnowledge: (taskId: string, body: {
    title: string; tldr: string; kind: string; fields: Record<string, unknown>;
    tags?: string[];
  }): Promise<TaskKnowledge> =>
    req("POST", `/tasks/${taskId}/knowledge`, body).then((r) => json<TaskKnowledge>(r)),
  deleteTaskKnowledge: (taskId: string, kid: string): Promise<void> =>
    req("DELETE", `/tasks/${taskId}/knowledge/${kid}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),

  // knowledge library（人工审计）
  listAllWorkspaceKnowledge: (params?: {
    status?: string; kind?: string; workspace_id?: string; q?: string;
    limit?: number; offset?: number;
  }): Promise<KnowledgePage<WorkspaceKnowledge>> => {
    const qs = new URLSearchParams();
    for (const [key, value] of Object.entries(params ?? {})) {
      if (value !== undefined && value !== null && value !== "") qs.set(key, String(value));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/knowledge/cards${suffix}`)
      .then((r) => json<KnowledgePage<WorkspaceKnowledge>>(r));
  },
  listAllTaskKnowledge: (params?: {
    status?: string; workspace_id?: string; q?: string; limit?: number; offset?: number;
  }): Promise<KnowledgePage<TaskKnowledge>> => {
    const qs = new URLSearchParams();
    for (const [key, value] of Object.entries(params ?? {})) {
      if (value !== undefined && value !== null && value !== "") qs.set(key, String(value));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/knowledge/task-cards${suffix}`)
      .then((r) => json<KnowledgePage<TaskKnowledge>>(r));
  },
  getKnowledgeStats: (): Promise<KnowledgeStats> =>
    authFetch(`${BASE}/knowledge/stats`).then((r) => json<KnowledgeStats>(r)),
  getRoleKnowledgeIndex: (role: string): Promise<RoleKnowledgeIndex> =>
    authFetch(`${BASE}/me/knowledge/index?role=${encodeURIComponent(role)}`)
      .then((r) => json<RoleKnowledgeIndex>(r)),
  searchRoleKnowledge: (role: string, q: string, limit = 20): Promise<{
    role_slug: string; query: string; count: number; results: KnowledgeHit[];
  }> => {
    const qs = new URLSearchParams({
      role, q, scope: "role", limit: String(limit),
    });
    return authFetch(`${BASE}/me/knowledge/search?${qs.toString()}`)
      .then((r) => json(r));
  },
  getRoleKnowledge: (role: string, noteId: string): Promise<KnowledgeHit> => {
    const qs = new URLSearchParams({ role });
    return authFetch(`${BASE}/me/knowledge/${encodeURIComponent(noteId)}?${qs.toString()}`)
      .then((r) => json<KnowledgeHit>(r));
  },
  deleteRoleKnowledge: (role: string, noteId: string): Promise<void> => {
    const qs = new URLSearchParams({ role });
    return req("DELETE", `/me/knowledge/${encodeURIComponent(noteId)}?${qs.toString()}`)
      .then((r) => { if (!r.ok) throw new Error(`${r.status} ${r.statusText}`); });
  },
  requestRoleKnowledgeCompletion: (role: string, noteId: string): Promise<{
    status: "requested" | "already_complete" | "already_queued" | "deduped";
    deduped?: boolean;
    role: string;
    task_id?: string;
    run_id?: string;
    wake_request_id?: number | null;
    queued?: boolean;
    completion?: KnowledgeCompletion | null;
  }> => {
    const qs = new URLSearchParams({ role });
    return req(
      "POST", `/me/knowledge/${encodeURIComponent(noteId)}/request-completion?${qs.toString()}`,
      {}).then((r) => json(r));
  },
};
