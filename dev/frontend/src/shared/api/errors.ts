/** 非 2xx 响应统一抛出的错误：保留原有可读消息，同时暴露状态码与结构化 detail。 */
export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(message: string, status: number, detail: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

/**
 * 结构化状态码判断：只认 `ApiError` 的 `status`，不匹配错误消息文本。
 * 字符串里恰好包含 "404" 的瞬时错误不能被误判成“任务已删除”。
 */
export function isApiErrorStatus(err: unknown, status: number): boolean {
  return err instanceof ApiError && err.status === status;
}

export function isNotFound(err: unknown): boolean {
  return isApiErrorStatus(err, 404);
}

/** 最终评审 409：任务已启用问题板但尚未完成/仍有未确认 findings。 */
export function isIssueBoardConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409
    && typeof err.message === "string"
    && err.message.includes("issue board");
}

/**
 * 最终评审 409 的另一类：任务已不处于 in_review（重复提交、另一入口已通过、
 * 或已被收口）。这是状态已推进，不是操作失败；调用方应刷新而不是显示原始错误。
 */
export function isTaskReviewStateConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409
    && typeof err.message === "string"
    && /expected in_review/i.test(err.message);
}

export interface RevisionImpactBlockedStep {
  step_id?: string | null;
  status?: string;
  reason?: string;
}

/** 后端工作流修订的 impact 报告（preview/apply 共用）。 */
export interface RevisionImpact {
  classification:
    | "safe_loop"
    | "safe_future"
    | "safe_external"
    | "requires_restart"
    | "stale"
    | "invalid"
    | string;
  safe: boolean;
  summary: string;
  affected_steps?: string[];
  blocked_by?: RevisionImpactBlockedStep[];
  diff?: Record<string, unknown>;
  [key: string]: unknown;
}

interface RevisionConflictDetail {
  message?: string;
  impact?: RevisionImpact;
  [key: string]: unknown;
}

const REVISION_CONFLICTS = new Set(["stale", "requires_restart"]);
const MAX_BLOCKED_STEPS = 3;

/** 提取 impact.blocked_by 中去重后的 step_id，最多返回三个。 */
function blockedStepIds(impact: RevisionImpact): string[] {
  const seen = new Set<string>();
  const steps: string[] = [];
  for (const blocked of impact.blocked_by ?? []) {
    const stepId = blocked?.step_id;
    if (!stepId || seen.has(stepId)) continue;
    seen.add(stepId);
    steps.push(stepId);
    if (steps.length >= MAX_BLOCKED_STEPS) break;
  }
  return steps;
}

/**
 * 识别工作流修订 409：仅当状态码为 409 且 detail.impact.classification 是
 * stale / requires_restart 时返回可操作提示；其他错误返回 null，交回原错误处理。
 */
export function parseRevisionConflict(err: unknown): string | null {
  if (!(err instanceof ApiError) || err.status !== 409) return null;
  const detail = err.detail;
  if (detail == null || typeof detail !== "object") return null;
  const impact = (detail as RevisionConflictDetail).impact;
  if (!impact || !REVISION_CONFLICTS.has(impact.classification)) return null;

  const steps = blockedStepIds(impact);
  const stepText = steps.length ? `（${steps.join("、")}）` : "";
  if (impact.classification === "stale") {
    return `修订目标已推进或状态改变${stepText}，请重新预览并提交`;
  }
  return `目标/下游步骤正在运行${stepText}，请等 run 结束后重新预览并提交`;
}
