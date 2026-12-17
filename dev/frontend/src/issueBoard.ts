/** 任务档案问题板区的纯函数视图模型（v1.87.7：仅在创建任务时启用）。 */

export interface IssueBoardTaskFacts {
  issue_board_enabled?: boolean | null;
  archived_at?: string | null;
}

export interface IssueBoardSideState {
  enabled: boolean;
  archived: boolean;
  /** 所有可读用户都能打开已启用的问题板。 */
  canOpen: boolean;
}

/** Structural slice of `FindingSummary` consumed by readiness/board helpers. */
export interface FindingBoardSummaryFacts {
  board?: { status?: string | null; summary?: string | null } | null;
  counts?: Record<string, number> | null;
  total?: number;
  all_total?: number;
  pending?: number;
  gating_pending?: number;
  pending_gating?: number;
  empty?: boolean;
  has_reviewers?: boolean;
  auto_passed?: boolean;
  human_can_complete?: boolean;
  review_ready?: boolean;
  final_summary?: string;
  reviewers?: string[] | null;
  board_reviewer_roles?: string[] | null;
}

/** 任务档案侧栏问题板区的可见/可操作状态。 */
export function issueBoardSideState(
  task: Pick<IssueBoardTaskFacts, "issue_board_enabled" | "archived_at">,
): IssueBoardSideState {
  const enabled = Boolean(task.issue_board_enabled);
  const archived = Boolean(task.archived_at);
  return {
    enabled,
    archived,
    canOpen: enabled,
  };
}

function pendingCountOf(summary: FindingBoardSummaryFacts): number {
  if (typeof summary.pending === "number") return summary.pending;
  const counts = summary.counts ?? {};
  return (counts.submitted ?? 0)
    + (counts.changes_requested ?? 0)
    + (counts.draft ?? 0);
}

function gatingPendingOf(summary: FindingBoardSummaryFacts): number {
  return summary.gating_pending ?? summary.pending_gating ?? 0;
}

function hasReviewersOf(summary: FindingBoardSummaryFacts): boolean {
  if (typeof summary.has_reviewers === "boolean") return summary.has_reviewers;
  return Boolean(
    (summary.reviewers?.length ?? 0) > 0
    || (summary.board_reviewer_roles?.length ?? 0) > 0,
  );
}

function boardCompleted(summary: FindingBoardSummaryFacts): boolean {
  return summary.board?.status === "completed";
}

export interface TaskReviewReadiness {
  /** Whether the task-level "通过" button may be enabled. */
  ready: boolean;
  /** Summary still loading: don't lock the button; backend still enforces. */
  unknown: boolean;
  autoPassed: boolean;
  humanCanComplete: boolean;
  gatingPending: number;
  /** Actionable banner/button-title copy; null when no extra warning is needed. */
  message: string | null;
  /** Positive note for a ready auto-passed board. */
  note: string | null;
  canOpenBoard: boolean;
  actionLabel: string | null;
}

/**
 * Align the task-detail final-review gate with backend blockers (v1.87.7).
 *
 * - Empty no-reviewer auto-passed boards are ready.
 * - Completed boards with only non-gating submitted findings are ready (H6/5B).
 * - Incomplete / reviewer-bound / gating-pending boards block with actionable copy.
 */
export function taskReviewReadiness(
  task: Pick<IssueBoardTaskFacts, "issue_board_enabled">,
  summary: FindingBoardSummaryFacts | null,
): TaskReviewReadiness {
  if (!task.issue_board_enabled) {
    return {
      ready: true,
      unknown: false,
      autoPassed: false,
      humanCanComplete: false,
      gatingPending: 0,
      message: null,
      note: null,
      canOpenBoard: false,
      actionLabel: null,
    };
  }
  const canOpenBoard = true;
  const actionLabel = "打开问题板";
  if (!summary) {
    return {
      ready: true,
      unknown: true,
      autoPassed: false,
      humanCanComplete: false,
      gatingPending: 0,
      message: "问题板状态加载中 —— 通过时后端仍会校验问题板",
      note: null,
      canOpenBoard,
      actionLabel,
    };
  }
  const autoPassed = Boolean(summary.auto_passed);
  const humanCanComplete = Boolean(summary.human_can_complete);
  const hasReviewers = hasReviewersOf(summary);
  const completed = boardCompleted(summary);
  const gatingPending = gatingPendingOf(summary);
  const ready = typeof summary.review_ready === "boolean"
    ? summary.review_ready
    : autoPassed || (completed && gatingPending === 0);

  let message: string | null = null;
  if (!ready) {
    if (!completed) {
      if (humanCanComplete) {
        message = "问题板已全部确认但尚未结单 —— 请在问题板完成结单后再通过";
      } else if (hasReviewers) {
        message = "问题板未完成 —— 等待审查者完成问题板并提交最终汇总";
      } else {
        const pending = pendingCountOf(summary);
        message = pending > 0
          ? `问题板还有 ${pending} 条 finding 待你确认真实/误报，确认后完成结单`
          : "问题板尚未完成 —— 请在问题板完成结单后再通过";
      }
    } else {
      message = gatingPending > 0
        ? `问题板还有 ${gatingPending} 条阻断级 finding 待你逐条确认`
        : "问题板尚未就绪 —— 请打开问题板查看待处理项";
    }
  }
  return {
    ready,
    unknown: false,
    autoPassed,
    humanCanComplete,
    gatingPending,
    message,
    note: ready && autoPassed && !completed
      ? "问题板为空且未绑定审查者，已自动放行"
      : null,
    canOpenBoard,
    actionLabel,
  };
}

export type BoardDisplayState =
  | "completed"
  | "auto_passed"
  | "waiting_human"
  | "in_progress";

export function boardDisplayState(
  summary: FindingBoardSummaryFacts | null,
): BoardDisplayState {
  if (!summary) return "in_progress";
  if (boardCompleted(summary)) return "completed";
  if (summary.auto_passed) return "auto_passed";
  if (summary.human_can_complete) return "waiting_human";
  return "in_progress";
}

export interface BoardCompletionState {
  /** Show the explicit human-complete action (non-empty, no reviewer, all decided). */
  visible: boolean;
  /** Empty no-reviewer board auto-passes: show informational state only. */
  autoPassed: boolean;
  /** Pre-filled required summary for the backend complete contract. */
  defaultSummary: string;
}

export function boardCompletionState(
  summary: FindingBoardSummaryFacts | null,
): BoardCompletionState {
  if (!summary) return { visible: false, autoPassed: false, defaultSummary: "" };
  const completed = boardCompleted(summary);
  const autoPassed = Boolean(summary.auto_passed) && !completed;
  const total = summary.total ?? summary.all_total ?? 0;
  const pending = pendingCountOf(summary);
  const hasReviewers = hasReviewersOf(summary);
  const visible = Boolean(summary.human_can_complete)
    && !completed
    && !autoPassed
    && total > 0
    && !hasReviewers
    && pending === 0;
  const existing = (summary.final_summary || summary.board?.summary || "").trim();
  const confirmed = summary.counts?.confirmed ?? 0;
  const falsePositive = summary.counts?.false_positive ?? 0;
  const defaultSummary = existing || (
    total > 0
      ? `问题板已确认：共 ${total} 条 finding（真实 ${confirmed} 条，误报 ${falsePositive} 条）。`
      : ""
  );
  return { visible, autoPassed, defaultSummary };
}

/** Side-panel copy for the new auto-pass/H6/human-completion semantics. */
export function issueBoardSideHint(
  summary: FindingBoardSummaryFacts | null,
): string | null {
  if (!summary) return null;
  const completed = boardCompleted(summary);
  const gatingPending = gatingPendingOf(summary);
  if (completed) {
    return gatingPending > 0
      ? `问题板还有 ${gatingPending} 条阻断级 finding 待人工确认。`
      : null;
  }
  if (summary.auto_passed) {
    return "问题板为空且未绑定审查者：最终评审自动放行。";
  }
  if (summary.human_can_complete) {
    return "全部 finding 已确认：可由人工在问题板完成结单。";
  }
  if (hasReviewersOf(summary)) {
    return "问题板尚未完成：等待审查者完成结单并提交最终汇总。";
  }
  const pending = pendingCountOf(summary);
  if (pending > 0) {
    return `问题板尚未完成：还有 ${pending} 条 finding 待人工确认，确认并结单后进入最终评审。`;
  }
  return "问题板尚未完成，最终评审需等待问题板就绪。";
}
