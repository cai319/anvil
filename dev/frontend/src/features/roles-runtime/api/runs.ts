import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";

/** 运行状态：由后端单一来源生成的枚举派生。 */
export type { RunStatus } from "../../../generated/statusVocabulary";

export type Run = Required<Schemas["RunOut"]>;
export type RunSummary = Required<Schemas["RunSummaryOut"]>;

export type TimelineEvent = Schemas["TimelineEventOut"];
export type TimelinePage = Schemas["TimelinePageOut"] & { next_cursor: string | null };

type ContextManifestBlock = Required<Schemas["ContextManifestBlockOut"]>;

export type ContextManifest = Required<
  Omit<Schemas["ContextManifestOut"], "blocks" | "omitted">
> & {
  blocks: ContextManifestBlock[];
  omitted: ContextManifestBlock[];
};

export const runsApi = {
  // runs（运行生命周期）
  listRuns: (): Promise<RunSummary[]> => authFetch(`${BASE}/runs`).then((r) => json<RunSummary[]>(r)),
  listActiveRuns: (): Promise<RunSummary[]> => authFetch(`${BASE}/runs?active=true`).then((r) => json<RunSummary[]>(r)),
  startRun: (roleSlug: string, taskId: string): Promise<Run> =>
    req("POST", `/runs`, { role_slug: roleSlug, task_id: taskId }).then((r) => json<Run>(r)),
  listRoleRuns: (roleSlug: string): Promise<RunSummary[]> =>
    authFetch(`${BASE}/runs?role_slug=${encodeURIComponent(roleSlug)}`).then((r) => json<RunSummary[]>(r)),
  getRun: (id: string): Promise<Run> => authFetch(`${BASE}/runs/${id}`).then((r) => json<Run>(r)),
  getRunTimeline: (id: string, opts?: { signal?: AbortSignal }): Promise<TimelineEvent[]> =>
    authFetch(`${BASE}/runs/${id}/timeline`, { signal: opts?.signal })
      .then((r) => json<TimelineEvent[]>(r)),
  getRunLog: (id: string, opts?: { signal?: AbortSignal }): Promise<Schemas["RunLogOut"]> =>
    authFetch(`${BASE}/runs/${id}/log`, { signal: opts?.signal }).then((r) => json(r)),
  getRunSnapshot: (id: string): Promise<Record<string, unknown>> =>
    authFetch(`${BASE}/runs/${id}/snapshot`).then((r) => json(r)),
  getRunContextManifest: (
    id: string, kind?: string, opts?: { signal?: AbortSignal },
  ): Promise<ContextManifest[]> =>
    authFetch(`${BASE}/runs/${id}/context-manifest${kind ? `?kind=${encodeURIComponent(kind)}` : ""}`,
      { signal: opts?.signal })
      .then((r) => json<ContextManifest[]>(r)),
  restartRun: (id: string): Promise<Schemas["RunResetOut"]> =>
    req("POST", `/runs/${id}/restart`, {}).then((r) => json(r)),
  sessionResetRun: (id: string): Promise<Schemas["RunResetOut"]> =>
    req("POST", `/runs/${id}/session-reset`, {}).then((r) => json(r)),
  fullResetRun: (id: string): Promise<Schemas["RunResetOut"]> =>
    req("POST", `/runs/${id}/full-reset`, {}).then((r) => json(r)),
  releaseRun: (id: string): Promise<void> =>
    req("DELETE", `/runs/${id}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
};
