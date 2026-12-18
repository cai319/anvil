import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { KnowledgeCompletion, QualityReport } from "./knowledge";

export interface Lesson {
  id: string;
  title: string;
  tldr: string;
  content: string;
  fields: Record<string, unknown>;
  tags: string[];
  source_task: string | null;
  source_role: string | null;
  source_repo?: string | null;
  repo: string;
  status: "pending" | "approved" | "rejected";
  lifecycle?: "active" | "archived" | "superseded";
  lifecycle_reason?: "needs_completion" | "manual" | "stale" | "superseded" | null;
  superseded_by?: string | null;
  archived_at?: string | null;
  quality?: QualityReport;
  ready?: boolean;
  submission_errors?: string[];
  completion?: KnowledgeCompletion | null;
  hit_count?: number;
  last_hit_at?: string | null;
  recall_count?: number;
  last_recall_at?: string | null;
  created_at: string;
  approved_at: string | null;
}

export interface LessonHealthRepo {
  repo: string;
  active: number;
  archived: number;
  superseded: number;
  ready: number;
  over_threshold: boolean;
}

export interface LessonHealth {
  soft_cap: number;
  repos: LessonHealthRepo[];
}

export const lessonsApi = {
  // lessons
  getLesson: (id: string, opts?: { signal?: AbortSignal }): Promise<Lesson> =>
    authFetch(`${BASE}/lessons/${encodeURIComponent(id)}`, { signal: opts?.signal })
      .then((r) => json<Lesson>(r)),
  updateLesson: (id: string, patch: {
    title?: string; tldr?: string; content?: string;
    fields?: Record<string, unknown>; tags?: string[]; repo?: string;
  }): Promise<Lesson> =>
    req("PUT", `/lessons/${encodeURIComponent(id)}`, patch).then((r) => json<Lesson>(r)),
  requestLessonCompletion: (id: string): Promise<{
    status: "requested" | "already_complete" | "already_queued" | "deduped";
    deduped?: boolean;
    role: string;
    task_id?: string;
    run_id?: string;
    wake_request_id?: number | null;
    missing?: string[];
    queued?: boolean;
    completion?: KnowledgeCompletion | null;
  }> =>
    req("POST", `/lessons/${encodeURIComponent(id)}/request-completion`, {})
      .then((r) => {
        if (r.status === 405) {
          throw new Error("当前后端进程未加载“补全字段”接口，请重启 Anvil 后端后重试");
        }
        return json(r);
      }),
  listLessons: (
    status?: string, lifecycle?: string, opts?: { signal?: AbortSignal },
  ): Promise<Lesson[]> => {
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    if (lifecycle) params.set("lifecycle", lifecycle);
    const qs = params.toString();
    return authFetch(`${BASE}/lessons${qs ? `?${qs}` : ""}`, { signal: opts?.signal })
      .then((r) => json(r));
  },
  lessonHealth: (): Promise<LessonHealth> =>
    authFetch(`${BASE}/lessons/health`).then((r) => json<LessonHealth>(r)),
  similarLessons: (id: string, limit = 3): Promise<Lesson[]> =>
    authFetch(`${BASE}/lessons/${encodeURIComponent(id)}/similar?limit=${limit}`)
      .then((r) => json<Lesson[]>(r)),
  reviewLessonConsolidation: (
    clusterId: string,
    verdict: "merge" | "keep_separate",
    note?: string,
  ): Promise<{
    cluster_id: string;
    resolved: boolean;
    verdict: string;
    state: string;
    submission_id?: string | null;
    canonical_id?: string | null;
    merged_from: string[];
    repos: string[];
  }> =>
    req("POST", "/lessons/consolidation/review", {
      cluster_id: clusterId, verdict, note,
    }).then((r) => json(r)),
  proposeLesson: (content: string, tags: string[], repo: string, extra?: {
    title?: string; tldr?: string; fields?: Record<string, unknown>;
  }): Promise<Lesson> =>
    req("POST", "/lessons/pending", { content, tags, repo, ...extra }).then((r) => json(r)),
  approveLesson: (id: string, replacesLessonId?: string | null): Promise<Lesson> =>
    req("POST", `/lessons/${id}/approve`,
      replacesLessonId ? { replaces_lesson_id: replacesLessonId } : {})
      .then((r) => json(r)),
  rejectLesson: (id: string): Promise<Lesson> => req("POST", `/lessons/${id}/reject`, {}).then((r) => json(r)),
  archiveLesson: (id: string, reason: "manual" | "stale" = "manual"): Promise<Lesson> =>
    req("POST", `/lessons/${id}/archive`, { reason }).then((r) => json(r)),
  restoreLesson: (id: string): Promise<Lesson> =>
    req("POST", `/lessons/${id}/restore`, {}).then((r) => json(r)),
  deleteLesson: (id: string): Promise<void> =>
    req("DELETE", `/lessons/${id}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
};
