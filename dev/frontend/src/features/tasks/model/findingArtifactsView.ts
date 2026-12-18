/**
 * finding 关联产物读模型：把 `GET /tasks/{tid}/findings/{fid}/artifacts`
 * 映射为可渲染结构。纯函数，不依赖 React。
 *
 * 只展示该 finding 自己的显式交付件与该 finding 名下的 POC artifacts；
 * 不做 step/file_path 模糊推导。
 */
import { deliverableFileUrl } from "./deliverablesView";

export interface FindingArtifactDeliverable {
  id: string;
  /** 稳定身份（= id）；后端 deliverable_id 的别名。 */
  deliverableId: string;
  kind: string;
  ref: string;
  title: string;
  description: string;
  role: string;
  origin: "auto" | "explicit";
  /** 该产物归属的 finding（稳定身份，不做路径推导）。 */
  findingId: string | null;
  /** 执行坐标；flat 产物没有 cycle/loop。 */
  workflowId: string | null;
  sliceId: string | null;
  cycleId: string | null;
  loopItemId: string | null;
  runId: string | null;
  /** URL 类交付件直达链接（仅 http(s)）。 */
  url: string | null;
  /** file 类交付件的鉴权端点路径。 */
  fileHref: string | null;
}

export interface FindingArtifactItem {
  jobId: string;
  relPath: string;
  sizeBytes: number;
  sha256: string;
  /** 产物已被清理；前端应禁用下载并标「已清理」。 */
  removed: boolean;
  removedAt: string | null;
}

export interface FindingArtifactJob {
  id: string;
  status: string;
  profile: string;
  createdAt: string;
  finishedAt: string | null;
  artifacts: FindingArtifactItem[];
}

export interface FindingArtifactsView {
  empty: boolean;
  count: number;
  deliverables: FindingArtifactDeliverable[];
  pocJobs: FindingArtifactJob[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : 0;
}

/** 只允许 http(s)，避免 javascript: 等协议被点开。 */
function safeUrl(ref: string): string | null {
  return /^https?:\/\//i.test(ref) ? ref : null;
}

function normalizeDeliverable(
  raw: unknown, taskId: string,
): FindingArtifactDeliverable | null {
  if (!isRecord(raw)) return null;
  const id = text(raw.id);
  const ref = text(raw.ref);
  if (!id || !ref) return null;
  const kind = text(raw.kind) || "file";
  const openable = raw.openable === true || kind === "file";
  return {
    id,
    deliverableId: text(raw.deliverable_id) || id,
    kind,
    ref,
    title: text(raw.title) || ref,
    description: text(raw.description),
    role: text(raw.role),
    origin: raw.origin === "explicit" ? "explicit" : "auto",
    findingId: text(raw.finding_id) || null,
    workflowId: text(raw.workflow_id) || null,
    sliceId: text(raw.slice_id) || null,
    cycleId: text(raw.cycle_id) || null,
    loopItemId: text(raw.loop_item_id) || null,
    runId: text(raw.run_id) || null,
    url: kind === "url" ? safeUrl(ref) : null,
    fileHref: kind === "file" && openable ? deliverableFileUrl(taskId, id) : null,
  };
}

function normalizeArtifact(
  raw: unknown, fallbackJobId: string,
): FindingArtifactItem | null {
  if (!isRecord(raw)) return null;
  const relPath = text(raw.rel_path);
  if (!relPath) return null;
  const removedAt = text(raw.removed_at) || null;
  return {
    jobId: text(raw.job_id) || fallbackJobId,
    relPath,
    sizeBytes: count(raw.size_bytes),
    sha256: text(raw.sha256),
    removed: removedAt !== null,
    removedAt,
  };
}

function normalizeJob(raw: unknown): FindingArtifactJob | null {
  if (!isRecord(raw)) return null;
  const id = text(raw.id);
  if (!id) return null;
  const rawArtifacts = Array.isArray(raw.artifacts) ? raw.artifacts : [];
  const artifacts = rawArtifacts
    .map((artifact) => normalizeArtifact(artifact, id))
    .filter((artifact): artifact is FindingArtifactItem => artifact !== null);
  // 没有产物的作业不算「关联产物」，避免空分组。
  if (artifacts.length === 0) return null;
  const finishedAt = text(raw.finished_at) || null;
  return {
    id,
    status: text(raw.status) || "unknown",
    profile: text(raw.profile),
    createdAt: text(raw.created_at),
    finishedAt,
    artifacts,
  };
}

/** 映射 finding 关联产物 payload；容忍缺字段与异常结构。 */
export function toFindingArtifactsView(
  payload: unknown, taskId = "",
): FindingArtifactsView {
  if (!isRecord(payload)) {
    return { empty: true, count: 0, deliverables: [], pocJobs: [] };
  }
  const rawDeliverables = Array.isArray(payload.deliverables) ? payload.deliverables : [];
  const deliverables = rawDeliverables
    .map((item) => normalizeDeliverable(item, taskId))
    .filter((item): item is FindingArtifactDeliverable => item !== null);

  const rawJobs = Array.isArray(payload.poc_jobs) ? payload.poc_jobs : [];
  const pocJobs = rawJobs
    .map(normalizeJob)
    .filter((job): job is FindingArtifactJob => job !== null);

  const artifactCount = pocJobs.reduce((sum, job) => sum + job.artifacts.length, 0);
  const total = deliverables.length + artifactCount;
  return {
    empty: total === 0,
    count: total,
    deliverables,
    pocJobs,
  };
}

/** 产物大小展示：与 PoC 面板一致的紧凑单位。 */
export function formatArtifactSize(sizeBytes: number): string {
  return `${sizeBytes}B`;
}
