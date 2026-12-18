import { BASE, authFetch, json, req } from "./http";
import type { Schemas } from "./http";
import { TERMINAL_BACKGROUND_JOB_STATUSES } from "../../generated/statusVocabulary";

export type BackgroundJob = Schemas["BackgroundJobOut"];

export function isTerminalJobStatus(status: string | undefined | null): boolean {
  return (TERMINAL_BACKGROUND_JOB_STATUSES as readonly string[]).includes(String(status || ""));
}

export function jobFailureMessage(job: BackgroundJob): string {
  const error = job.error ? String(job.error) : "";
  return error || `后台作业 ${job.id} 状态：${job.status}`;
}

export async function waitForBackgroundJob(
  jobId: string,
  options: {
    intervalMs?: number;
    timeoutMs?: number;
    onUpdate?: (job: BackgroundJob) => void;
  } = {},
): Promise<BackgroundJob> {
  const interval = Math.max(10, options.intervalMs ?? 250);
  const timeoutMs = options.timeoutMs ?? 120_000;
  const deadline = timeoutMs > 0 ? Date.now() + timeoutMs : Number.POSITIVE_INFINITY;
  for (;;) {
    const job = await jobsApi.getJob(jobId);
    options.onUpdate?.(job);
    if (isTerminalJobStatus(job.status)) return job;
    if (Date.now() >= deadline) {
      throw new Error(`后台作业 ${jobId} 超时未完成（${job.status}）`);
    }
    await new Promise((resolve) => setTimeout(resolve, interval));
  }
}

export const jobsApi = {
  getJob: (jobId: string, opts?: { signal?: AbortSignal }): Promise<BackgroundJob> =>
    authFetch(`${BASE}/jobs/${encodeURIComponent(jobId)}`, { signal: opts?.signal })
      .then((r) => json<BackgroundJob>(r)),

  listJobs: (params?: {
    kind?: string;
    status?: string;
    taskId?: string;
    limit?: number;
  }): Promise<BackgroundJob[]> => {
    const qs = new URLSearchParams();
    if (params?.kind) qs.set("kind", params.kind);
    if (params?.status) qs.set("status", params.status);
    if (params?.taskId) qs.set("task_id", params.taskId);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/jobs${suffix}`).then((r) => json<BackgroundJob[]>(r));
  },

  retryJob: (jobId: string): Promise<BackgroundJob> =>
    req("POST", `/jobs/${encodeURIComponent(jobId)}/retry`, {}).then((r) => json<BackgroundJob>(r)),

  waitForJob: waitForBackgroundJob,

  /** Resolve a job handle to its result, surfacing failed/timed-out status. */
  completeJob: async <T = unknown>(jobOrId: BackgroundJob | string): Promise<T> => {
    const handle = typeof jobOrId === "string" ? { id: jobOrId } as BackgroundJob : jobOrId;
    const done = isTerminalJobStatus(handle.status)
      ? handle
      : await waitForBackgroundJob(String(handle.id));
    if (done.status !== "succeeded") {
      throw new Error(jobFailureMessage(done));
    }
    return done.result as T;
  },

  /** POST an async-mode request and complete the returned job if 202. */
  resolveAsyncResponse: async <T = unknown>(res: Response): Promise<T> => {
    if (res.status === 202) {
      const handle = await json<BackgroundJob>(res);
      return jobsApi.completeJob<T>(handle);
    }
    return json<T>(res);
  },
};
