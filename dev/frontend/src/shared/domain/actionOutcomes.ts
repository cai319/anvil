/**
 * Shared mutation failure classification (#489).
 *
 * Mutations across task detail and the inbox need the same user-visible
 * outcomes: recoverable revision conflicts, review-state races, issue-board
 * gating, generic concurrent 409 conflicts, timeouts whose result is unknown,
 * and user aborts. Business copy lives here so components stop re-implementing
 * error branches.
 */
import {
  ApiError, isApiErrorStatus, isIssueBoardConflict,
  isTaskReviewStateConflict, parseRevisionConflict,
} from "../api/errors";
import { isTimeoutError } from "../api/requestControl";

export type ActionFailureKind =
  | "revision_conflict"
  | "issue_board_conflict"
  | "task_review_state_conflict"
  | "conflict"
  | "timeout"
  | "aborted"
  | "error";

export type ActionFailureSeverity = "notice" | "error" | "silent";

export interface ActionFailure {
  kind: ActionFailureKind;
  severity: ActionFailureSeverity;
  /** Human-readable outcome copy. */
  message: string;
  /** Recoverable in-page notice (revision/state/conflict/timeout) or null. */
  notice: string | null;
  /**
   * True when the request may have been applied but the client cannot be
   * certain (timeout or concurrent conflict): refresh before retrying.
   */
  ambiguous: boolean;
  retryable: boolean;
  /** Set for issue-board 409 so the caller can offer the board deep link. */
  boardBlockTaskId?: string;
}

export interface ActionFailureContext {
  taskId?: string | null;
}

const CONFLICT_NOTICE =
  "状态冲突：数据已被其他操作更新，已刷新最新状态，请确认后再操作";
const TIMEOUT_NOTICE =
  "操作超时，结果未知：请刷新确认最新状态后再重试";
const REVIEW_STATE_NOTICE = "该任务已不在待评审状态，页面已刷新";

function isConflictStatus(err: unknown): boolean {
  return isApiErrorStatus(err, 409);
}

/** Classify a failed mutation into a shared, explicit outcome. */
export function classifyActionFailure(
  err: unknown,
  context: ActionFailureContext = {},
): ActionFailure {
  if (err && typeof err === "object"
      && (err as { name?: unknown }).name === "AbortError") {
    const timeout = isTimeoutError(err);
    if (!timeout) {
      return {
        kind: "aborted",
        severity: "silent",
        message: "请求已取消",
        notice: null,
        ambiguous: false,
        retryable: false,
      };
    }
  }

  if (isTimeoutError(err)) {
    return {
      kind: "timeout",
      severity: "notice",
      message: TIMEOUT_NOTICE,
      notice: TIMEOUT_NOTICE,
      ambiguous: true,
      retryable: true,
    };
  }

  const revisionNotice = parseRevisionConflict(err);
  if (revisionNotice) {
    return {
      kind: "revision_conflict",
      severity: "notice",
      message: revisionNotice,
      notice: revisionNotice,
      ambiguous: false,
      retryable: true,
    };
  }

  if (context.taskId && isIssueBoardConflict(err)) {
    const message = "问题板尚未就绪，请先处理待确认 finding 或等待审查者结单";
    return {
      kind: "issue_board_conflict",
      severity: "notice",
      message,
      notice: message,
      ambiguous: false,
      retryable: true,
      boardBlockTaskId: context.taskId,
    };
  }

  if (context.taskId && isTaskReviewStateConflict(err)) {
    return {
      kind: "task_review_state_conflict",
      severity: "notice",
      message: REVIEW_STATE_NOTICE,
      notice: REVIEW_STATE_NOTICE,
      ambiguous: false,
      retryable: false,
    };
  }

  if (err instanceof ApiError && err.status === 409) {
    const detail = err.detail as { code?: string; message?: string } | null;
    const planMessage = typeof err.detail === "string" &&
      (err.detail.includes("quality_review_plan") || err.detail.includes("决策与复核安排"))
      ? err.detail.replace(/quality_review_plan\[(\d+)\]/g, (_, index) => "决策与复核第 " + (Number(index) + 1) + " 项")
      : null;
    const message = planMessage ?? (err.detail === "only blocker escalation todos can be dismissed"
      ? "该待办不能直接关闭，请在收件箱选择可用的恢复操作。"
      : detail?.code === "recovery_unavailable" ? detail.message : null);
    if (message) {
      return {
        kind: "conflict", severity: "notice", message, notice: message,
        ambiguous: false, retryable: false,
      };
    }
  }

  if (isConflictStatus(err)) {
    return {
      kind: "conflict",
      severity: "notice",
      message: CONFLICT_NOTICE,
      notice: CONFLICT_NOTICE,
      ambiguous: true,
      retryable: true,
    };
  }

  const message = err instanceof Error ? err.message : String(err);
  return {
    kind: "error",
    severity: "error",
    message,
    notice: null,
    ambiguous: false,
    retryable: true,
  };
}

/** Expose conflict status without duplicating ApiError checks at call sites. */
export function isActionConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409;
}
