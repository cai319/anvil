import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";
import type { DeliverableItem } from "./tasks";

interface FindingVerification {
  status: "verified" | "pending" | "failed" | "blocked" | "none";
  job_id?: string;
  updated_at?: string;
}

export type Finding = Required<Schemas["FindingOut"]> & {
  verification?: FindingVerification;
};

interface PocPhase {
  seq: number;
  phase: string;
  name: string;
  status: string;
  exit_code?: number | null;
  signal?: string | null;
  timed_out?: number | boolean;
  duration_ms?: number | null;
}

export interface PocArtifact {
  job_id: string;
  rel_path: string;
  size_bytes: number;
  sha256: string;
  removed_at?: string | null;
  created_at?: string | null;
}

/** finding 名下 POC 作业及其产物（GET /tasks/{tid}/findings/{fid}/artifacts）。 */
export interface FindingPocArtifact {
  job_id: string;
  rel_path: string;
  size_bytes: number;
  sha256?: string | null;
  removed_at?: string | null;
  created_at?: string | null;
}

export interface FindingPocJob {
  id: string;
  poc_job_id?: string | null;
  sandbox_tier?: string | null;
  status: string;
  profile?: string | null;
  created_at?: string | null;
  finished_at?: string | null;
  artifacts?: FindingPocArtifact[];
}

export interface FindingArtifacts {
  task_id: string;
  finding_id: string;
  count: number;
  deliverable_count: number;
  poc_artifact_count: number;
  deliverables: DeliverableItem[];
  poc_jobs: FindingPocJob[];
  evidence?: Record<string, unknown>[];
}

interface JunitSummary {
  tests: number;
  failures: number;
  errors: number;
  skipped: number;
}

interface CheckResult {
  run_id: string;
  check_id?: string | null;
  kind?: string | null;
  command?: string | null;
  exit_code?: number | null;
  signal?: string | null;
  timed_out?: boolean;
  junit_summary?: JunitSummary | null;
  collected_count?: number | null;
  collected_baseline?: number | null;
  classification?: "passed" | "valid_red" | "trivial_red" | "harness_error" | null;
  cause?: string | null;
  failure_types?: string[];
  env_hash?: string | null;
  duration_ms?: number | null;
  status?: string | null;
  red_exit_code?: number | null;
  path?: string | null;
  contains?: string | null;
}

export interface PocJob {
  id: string;
  kind?: string;
  tier?: string | null;
  sandbox_tier?: string | null;
  poc_job_id?: string | null;
  workflow_id?: string | null;
  slice_id?: string | null;
  cycle_id?: string | null;
  loop_item_id?: string | null;
  run_id?: string | null;
  attempt_id?: string | null;
  status: string;
  profile: string;
  task_id?: string | null;
  finding_id?: string | null;
  created_by: string;
  created_by_type?: string;
  approval_status?: string;
  approved_by?: string | null;
  approval_note?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  exit_code?: number | null;
  signal?: string | null;
  failure_reason?: string | null;
  native_job_id?: string | null;
  spec?: {
    network?: string;
    resources?: Record<string, number>;
    check?: {
      id?: string;
      kind?: string;
      cmd?: string | null;
      argv?: string[] | null;
      junit?: string[];
      exit_code?: number;
      red_exit_code?: number;
      path?: string | null;
      contains?: string | null;
    };
    [key: string]: unknown;
  };
  evidence?: Record<string, unknown>;
  check_result?: CheckResult | null;
  phases?: PocPhase[];
  artifacts?: PocArtifact[];
}

type FindingInput = Partial<Omit<Finding,
  "id" | "task_id" | "author_role" | "status" | "version" |
  "created_at" | "updated_at" | "submitted_at" | "decided_by" |
  "decided_at" | "decision_note" | "external_id" | "external_source" |
  "external_submitted_at">>;

export interface FindingBatchItem {
  finding_id: string;
  title: string;
  severity: string;
  risk_type: string;
}

/** H6 batch preview/confirm result; only non-gating findings are eligible. */
export interface FindingBatchResult {
  task_id: string;
  mode: "preview" | "confirm";
  scope: string;
  batch_id?: string | null;
  preview_id?: string | null;
  count: number;
  confirmed: number;
  finding_ids: string[];
  gating_skipped: string[];
  skipped: { finding_id: string; reason: string }[];
  sample: FindingBatchItem[];
  filters: Record<string, unknown>;
}

export interface FindingBatchInput {
  finding_ids?: string[];
  severity?: string;
  risk_type?: string;
  board?: boolean;
  note?: string;
  preview_id?: string;
}

export interface FindingExportResult {
  source: string;
  submitted_at: string;
  submitted: { finding_id: string; external_id: string }[];
  failed: { finding_id: string; error: string }[];
}

export type FindingBoard = Required<Schemas["FindingBoardOut"]>;

export type FindingSummary = Required<
  Omit<Schemas["FindingSummaryOut"], "board" | "items">
> & {
  board: FindingBoard;
  items?: Finding[];
};

export type FindingSchema = Required<Schemas["FindingSchemaOut"]>;

export const findingsApi = {
  // issue board / findings
  getFindingSchema: (taskId: string, opts?: { signal?: AbortSignal }): Promise<FindingSchema> =>
    authFetch(`${BASE}/tasks/${taskId}/findings/schema`, { signal: opts?.signal })
      .then((r) => json<FindingSchema>(r)),
  getFindingSummary: (
    taskId: string, opts?: { signal?: AbortSignal },
  ): Promise<FindingSummary> =>
    authFetch(`${BASE}/tasks/${taskId}/findings/summary`, { signal: opts?.signal })
      .then((r) => json<FindingSummary>(r)),
  listFindings: (taskId: string, params?: {
    status?: string; severity?: string; risk_type?: string; q?: string;
    signal?: AbortSignal;
  }): Promise<FindingSummary & { items: Finding[] }> => {
    const { signal, ...filters } = params ?? {};
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(filters)) {
      if (v) qs.set(k, String(v));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/tasks/${taskId}/findings${suffix}`, { signal })
      .then((r) => json(r));
  },
  getFinding: (
    taskId: string, fid: string, opts?: { signal?: AbortSignal },
  ): Promise<Finding> =>
    authFetch(`${BASE}/tasks/${taskId}/findings/${fid}`, { signal: opts?.signal })
      .then((r) => json<Finding>(r)),
  /** finding 关联产物：显式 `finding_id` 交付件 + 该 finding 的 POC artifacts。 */
  getFindingArtifacts: (
    taskId: string, fid: string, opts?: { signal?: AbortSignal },
  ): Promise<FindingArtifacts> =>
    authFetch(`${BASE}/tasks/${taskId}/findings/${fid}/artifacts`, { signal: opts?.signal })
      .then((r) => json<FindingArtifacts>(r)),
  createFinding: (taskId: string, body: FindingInput & { title: string }): Promise<Finding> =>
    req("POST", `/tasks/${taskId}/findings`, body).then((r) => json<Finding>(r)),
  updateFinding: (taskId: string, fid: string, body: FindingInput): Promise<Finding> =>
    req("PATCH", `/tasks/${taskId}/findings/${fid}`, body).then((r) => json<Finding>(r)),
  submitFinding: (taskId: string, fid: string): Promise<Finding> =>
    req("POST", `/tasks/${taskId}/findings/${fid}/submit`, {}).then((r) => json<Finding>(r)),
  exportFinding: (taskId: string, fid: string): Promise<Finding> =>
    req("POST", `/tasks/${taskId}/findings/${fid}/external-submit`, {})
      .then((r) => json<Finding>(r)),
  exportFindings: (taskId: string, findingIds?: string[]): Promise<FindingExportResult> =>
    req("POST", `/tasks/${taskId}/findings/external-submit`,
      findingIds ? { finding_ids: findingIds } : {})
      .then((r) => json<FindingExportResult>(r)),
  confirmFinding: (taskId: string, fid: string, note?: string): Promise<Finding> =>
    req("POST", `/tasks/${taskId}/findings/${fid}/confirm`, { note }).then((r) => json<Finding>(r)),
  /** H6 preview: counts, gating-skipped and a sample; changes nothing. */
  previewFindingBatch: (taskId: string, body?: FindingBatchInput): Promise<FindingBatchResult> =>
    req("POST", `/tasks/${taskId}/findings/batch/preview`, body || {})
      .then((r) => json<FindingBatchResult>(r)),
  /** H6 confirm: one audited batch of non-gating findings; gating stays manual. */
  confirmFindingBatch: (taskId: string, body?: FindingBatchInput): Promise<FindingBatchResult> =>
    req("POST", `/tasks/${taskId}/findings/batch/confirm`, body || {})
      .then((r) => json<FindingBatchResult>(r)),
  falsePositiveFinding: (taskId: string, fid: string, note?: string): Promise<Finding> =>
    req("POST", `/tasks/${taskId}/findings/${fid}/false-positive`, { note }).then((r) => json<Finding>(r)),
  requestFindingChanges: (taskId: string, fid: string, note: string): Promise<Finding> =>
    req("POST", `/tasks/${taskId}/findings/${fid}/request-changes`, { note }).then((r) => json<Finding>(r)),
  reopenFinding: (taskId: string, fid: string, note: string): Promise<Finding> =>
    req("POST", `/tasks/${taskId}/findings/${fid}/reopen`, { note }).then((r) => json<Finding>(r)),
  deleteFinding: (taskId: string, fid: string): Promise<unknown> =>
    req("DELETE", `/tasks/${taskId}/findings/${fid}`).then((r) => json(r)),
  listPocJobs: (
    params?: { task_id?: string; finding_id?: string; status?: string },
    opts?: { signal?: AbortSignal },
  ): Promise<PocJob[]> => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params || {})) {
      if (v) qs.set(k, String(v));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/poc-jobs${suffix}`, { signal: opts?.signal })
      .then((r) => json<PocJob[]>(r));
  },
  getPocJob: (id: string): Promise<PocJob> =>
    authFetch(`${BASE}/poc-jobs/${id}`).then((r) => json<PocJob>(r)),
  createPocJob: (spec: Record<string, unknown>): Promise<PocJob> =>
    req("POST", "/poc-jobs", spec).then((r) => json<PocJob>(r)),
  getPocJobLog: (id: string): Promise<{ exists: boolean; content: string }> =>
    authFetch(`${BASE}/poc-jobs/${id}/log`).then((r) => json(r)),
  getPocJobEvidence: (id: string): Promise<Record<string, unknown>> =>
    authFetch(`${BASE}/poc-jobs/${id}/evidence`).then((r) => json(r)),
  listPocArtifacts: (id: string): Promise<PocArtifact[]> =>
    authFetch(`${BASE}/poc-jobs/${id}/artifacts`).then((r) => json<PocArtifact[]>(r)),
  approvePocJob: (id: string, note?: string): Promise<PocJob> =>
    req("POST", `/poc-jobs/${id}/approve`, { note }).then((r) => json<PocJob>(r)),
  rejectPocJob: (id: string, note?: string): Promise<PocJob> =>
    req("POST", `/poc-jobs/${id}/reject`, { note }).then((r) => json<PocJob>(r)),
  cancelPocJob: (id: string): Promise<PocJob> =>
    req("POST", `/poc-jobs/${id}/cancel`, {}).then((r) => json<PocJob>(r)),
  downloadPocArtifact: async (jobId: string, relPath: string): Promise<Blob> => {
    const encoded = relPath.split("/").map(encodeURIComponent).join("/");
    const res = await authFetch(`${BASE}/poc-jobs/${jobId}/artifacts/${encoded}`);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.blob();
  },
  listCheckJobs: (
    params?: { task_id?: string; status?: string },
    opts?: { signal?: AbortSignal },
  ): Promise<PocJob[]> => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params || {})) {
      if (v) qs.set(k, String(v));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return authFetch(`${BASE}/check-jobs${suffix}`, { signal: opts?.signal })
      .then((r) => json<PocJob[]>(r));
  },
  getCheckJob: (id: string): Promise<PocJob> =>
    authFetch(`${BASE}/check-jobs/${id}`).then((r) => json<PocJob>(r)),
  createCheckJob: (spec: Record<string, unknown>): Promise<PocJob> =>
    req("POST", "/check-jobs", spec).then((r) => json<PocJob>(r)),
  getCheckJobResult: (id: string): Promise<CheckResult> =>
    authFetch(`${BASE}/check-jobs/${id}/result`).then((r) => json<CheckResult>(r)),
  getCheckJobLog: (id: string): Promise<{ exists: boolean; content: string }> =>
    authFetch(`${BASE}/check-jobs/${id}/log`).then((r) => json(r)),
  listCheckArtifacts: (id: string): Promise<PocArtifact[]> =>
    authFetch(`${BASE}/check-jobs/${id}/artifacts`).then((r) => json<PocArtifact[]>(r)),
  approveCheckJob: (id: string, note?: string): Promise<PocJob> =>
    req("POST", `/check-jobs/${id}/approve`, { note }).then((r) => json<PocJob>(r)),
  rejectCheckJob: (id: string, note?: string): Promise<PocJob> =>
    req("POST", `/check-jobs/${id}/reject`, { note }).then((r) => json<PocJob>(r)),
  cancelCheckJob: (id: string): Promise<PocJob> =>
    req("POST", `/check-jobs/${id}/cancel`, {}).then((r) => json<PocJob>(r)),
  completeFindingBoard: (taskId: string, summary: string): Promise<FindingSummary> =>
    req("POST", `/tasks/${taskId}/findings/complete`, { summary }).then((r) => json<FindingSummary>(r)),
  reopenFindingBoard: (taskId: string, note: string): Promise<FindingSummary> =>
    req("POST", `/tasks/${taskId}/findings/reopen`, { note }).then((r) => json<FindingSummary>(r)),
  setTaskReviewers: (taskId: string, roles: string[]): Promise<FindingSummary> =>
    req("POST", `/tasks/${taskId}/reviewers`, { roles }).then((r) => json<FindingSummary>(r)),
  removeTaskReviewer: (taskId: string, role: string): Promise<FindingSummary> =>
    req("DELETE", `/tasks/${taskId}/reviewers/${encodeURIComponent(role)}`).then((r) => json<FindingSummary>(r)),
};
