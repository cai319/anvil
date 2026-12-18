import { describe, expect, it } from "vitest";
import {
  boardCompletionState,
  boardDisplayState,
  issueBoardSideHint,
  issueBoardSideState,
  taskReviewReadiness,
  type FindingBoardSummaryFacts,
} from "./issueBoard";

describe("issueBoardSideState", () => {
  it("hides the board for tasks created without an issue board", () => {
    const state = issueBoardSideState({ issue_board_enabled: false });
    expect(state.enabled).toBe(false);
    expect(state.canOpen).toBe(false);
    expect(state.archived).toBe(false);
  });

  it("lets any reader open an enabled board", () => {
    const enabled = issueBoardSideState({ issue_board_enabled: true });
    expect(enabled.enabled).toBe(true);
    expect(enabled.canOpen).toBe(true);
  });

  it("keeps archived enabled boards readable but hides disabled archived tasks", () => {
    const archivedEnabled = issueBoardSideState({
      issue_board_enabled: true,
      archived_at: "2026-01-01T00:00:00+00:00",
    });
    expect(archivedEnabled.canOpen).toBe(true);
    const archived = issueBoardSideState({
      issue_board_enabled: false,
      archived_at: "2026-01-01T00:00:00+00:00",
    });
    expect(archived.archived).toBe(true);
    expect(archived.canOpen).toBe(false);
  });
});

const boardSummary = (
  overrides: Partial<FindingBoardSummaryFacts> = {},
): FindingBoardSummaryFacts => ({
  board: { status: "in_progress", summary: "" },
  counts: {},
  total: 0,
  pending: 0,
  gating_pending: 0,
  has_reviewers: false,
  auto_passed: false,
  human_can_complete: false,
  review_ready: false,
  ...overrides,
});

describe("taskReviewReadiness", () => {
  it("treats disabled boards as ready without an open action", () => {
    const readiness = taskReviewReadiness(
      { issue_board_enabled: false }, boardSummary({ review_ready: false }));
    expect(readiness.ready).toBe(true);
    expect(readiness.canOpenBoard).toBe(false);
    expect(readiness.message).toBeNull();
  });

  it("does not lock the button while the summary is still loading", () => {
    const readiness = taskReviewReadiness({ issue_board_enabled: true }, null);
    expect(readiness.unknown).toBe(true);
    expect(readiness.ready).toBe(true);
    expect(readiness.canOpenBoard).toBe(true);
    expect(readiness.message).toContain("加载中");
  });

  it("auto-passes an empty no-reviewer board", () => {
    const readiness = taskReviewReadiness(
      { issue_board_enabled: true },
      boardSummary({
        total: 0,
        empty: true,
        auto_passed: true,
        review_ready: true,
        board: { status: "in_progress", summary: "" },
      }),
    );
    expect(readiness.ready).toBe(true);
    expect(readiness.autoPassed).toBe(true);
    expect(readiness.message).toBeNull();
    expect(readiness.note).toContain("自动放行");
  });

  it("is ready when a completed board only has non-gating submitted findings (H6)", () => {
    const readiness = taskReviewReadiness(
      { issue_board_enabled: true },
      boardSummary({
        board: { status: "completed", summary: "完成" },
        total: 2,
        pending: 1,
        gating_pending: 0,
        counts: { submitted: 1, confirmed: 1 },
        review_ready: true,
      }),
    );
    expect(readiness.ready).toBe(true);
    expect(readiness.gatingPending).toBe(0);
    expect(readiness.message).toBeNull();
  });

  it("blocks on undecided gating findings even after the board is completed", () => {
    const readiness = taskReviewReadiness(
      { issue_board_enabled: true },
      boardSummary({
        board: { status: "completed", summary: "完成" },
        total: 2,
        pending: 2,
        gating_pending: 2,
        counts: { submitted: 2 },
        review_ready: false,
      }),
    );
    expect(readiness.ready).toBe(false);
    expect(readiness.gatingPending).toBe(2);
    expect(readiness.message).toContain("2 条阻断");
  });

  it("blocks an incomplete reviewer-bound board without a dead-end completion hint", () => {
    const readiness = taskReviewReadiness(
      { issue_board_enabled: true },
      boardSummary({
        has_reviewers: true,
        total: 1,
        pending: 1,
        gating_pending: 1,
        review_ready: false,
      }),
    );
    expect(readiness.ready).toBe(false);
    expect(readiness.message).toContain("等待审查者");
    expect(readiness.message).not.toContain("人工完成结单");
  });

  it("asks a no-reviewer board owner to decide pending findings or complete it", () => {
    const pending = taskReviewReadiness(
      { issue_board_enabled: true },
      boardSummary({
        has_reviewers: false,
        total: 2,
        pending: 2,
        gating_pending: 1,
        review_ready: false,
      }),
    );
    expect(pending.ready).toBe(false);
    expect(pending.message).toContain("2 条 finding");

    const completable = taskReviewReadiness(
      { issue_board_enabled: true },
      boardSummary({
        has_reviewers: false,
        total: 2,
        pending: 0,
        human_can_complete: true,
        review_ready: false,
      }),
    );
    expect(completable.ready).toBe(false);
    expect(completable.message).toContain("尚未结单");
    expect(completable.actionLabel).toBe("打开问题板");
  });
});

describe("boardDisplayState and completion state", () => {
  it("distinguishes completed, auto-passed, human-completable and in-progress boards", () => {
    expect(boardDisplayState(boardSummary({
      board: { status: "completed", summary: "完成" },
      review_ready: true,
      auto_passed: true,
    }))).toBe("completed");
    expect(boardDisplayState(boardSummary({
      auto_passed: true,
      review_ready: true,
      empty: true,
    }))).toBe("auto_passed");
    expect(boardDisplayState(boardSummary({
      human_can_complete: true,
      total: 1,
      board: { status: "in_progress", summary: "" },
    }))).toBe("waiting_human");
    expect(boardDisplayState(null)).toBe("in_progress");
  });

  it("offers explicit human completion only for a non-empty no-reviewer board", () => {
    const state = boardCompletionState(boardSummary({
      human_can_complete: true,
      has_reviewers: false,
      total: 2,
      pending: 0,
      counts: { confirmed: 1, false_positive: 1 },
      board: { status: "in_progress", summary: "" },
      final_summary: "",
    }));
    expect(state.visible).toBe(true);
    expect(state.autoPassed).toBe(false);
    expect(state.defaultSummary).toContain("共 2 条");
    expect(state.defaultSummary).toContain("真实 1 条");
    expect(state.defaultSummary).toContain("误报 1 条");
  });

  it("prefers an existing final summary as the completion default", () => {
    const state = boardCompletionState(boardSummary({
      human_can_complete: true,
      total: 1,
      counts: { confirmed: 1 },
      final_summary: "人工确认最终汇总",
      board: { status: "in_progress", summary: "" },
    }));
    expect(state.visible).toBe(true);
    expect(state.defaultSummary).toBe("人工确认最终汇总");
  });

  it("shows auto-pass state without a required human completion action", () => {
    const state = boardCompletionState(boardSummary({
      auto_passed: true,
      empty: true,
      total: 0,
      human_can_complete: true,
      review_ready: true,
    }));
    expect(state.autoPassed).toBe(true);
    expect(state.visible).toBe(false);
  });

  it("hides the human completion action for reviewer-bound, completed or pending boards", () => {
    expect(boardCompletionState(boardSummary({
      human_can_complete: true, has_reviewers: true, total: 1,
    })).visible).toBe(false);
    expect(boardCompletionState(boardSummary({
      human_can_complete: true, total: 1,
      board: { status: "completed", summary: "完成" },
    })).visible).toBe(false);
    expect(boardCompletionState(boardSummary({
      human_can_complete: true, total: 1, pending: 1,
    })).visible).toBe(false);
  });
});

describe("issueBoardSideHint", () => {
  it("explains auto-pass, H6 readiness and human completion states", () => {
    expect(issueBoardSideHint(boardSummary({
      auto_passed: true, empty: true, review_ready: true,
    }))).toContain("自动放行");
    expect(issueBoardSideHint(boardSummary({
      board: { status: "completed", summary: "完成" },
      pending: 1, gating_pending: 0, review_ready: true,
    }))).toBeNull();
    expect(issueBoardSideHint(boardSummary({
      board: { status: "completed", summary: "完成" },
      pending: 1, gating_pending: 1, review_ready: false,
    }))).toContain("1 条阻断");
    expect(issueBoardSideHint(boardSummary({
      human_can_complete: true, total: 1,
      board: { status: "in_progress", summary: "" },
    }))).toContain("人工");
    expect(issueBoardSideHint(boardSummary({
      has_reviewers: true, total: 1, pending: 1,
    }))).toContain("审查者");
    expect(issueBoardSideHint(boardSummary({
      has_reviewers: false, total: 2, pending: 2,
    }))).toContain("2 条 finding");
    expect(issueBoardSideHint(null)).toBeNull();
  });
});
