import { describe, expect, it } from "vitest";
import {
  ApiError,
  isApiErrorStatus,
  isIssueBoardConflict,
  isNotFound,
  isTaskReviewStateConflict,
  parseRevisionConflict,
} from "./errors";

describe("isNotFound", () => {
  it("detects 404 from the structured status, not the message text", () => {
    expect(isNotFound(new ApiError("任务不存在", 404, "任务不存在"))).toBe(true);
    // 消息里带 404 但不是结构化 404 的错误不能被当成“任务已删除”。
    expect(isNotFound(new Error("500: upstream said 404"))).toBe(false);
    expect(isNotFound(new ApiError("服务器错误", 500, "boom"))).toBe(false);
  });

  it("is false for non-ApiError values", () => {
    expect(isNotFound("404 Not Found")).toBe(false);
    expect(isNotFound(null)).toBe(false);
    expect(isNotFound(undefined)).toBe(false);
  });

  it("matches an arbitrary status via isApiErrorStatus", () => {
    expect(isApiErrorStatus(new ApiError("conflict", 409, null), 409)).toBe(true);
    expect(isApiErrorStatus(new ApiError("conflict", 409, null), 404)).toBe(false);
    expect(isApiErrorStatus({ status: 404 }, 404)).toBe(false);
  });
});

describe("isIssueBoardConflict", () => {
  it("detects the 409 final-review board gate", () => {
    expect(isIssueBoardConflict(new ApiError(
      "409 Conflict: issue board is not completed; finish all findings "
      + "and mark the board complete before approving the task",
      409, { detail: "issue board is not completed" }))).toBe(true);
    expect(isIssueBoardConflict(new ApiError(
      "409 Conflict: issue board still has unconfirmed findings", 409, null)))
      .toBe(true);
  });

  it("rejects other 409s and non-ApiError values", () => {
    expect(isIssueBoardConflict(new ApiError("409 Conflict", 409, null))).toBe(false);
    expect(isIssueBoardConflict(new ApiError("issue board", 500, null))).toBe(false);
    expect(isIssueBoardConflict(new Error("issue board is not completed"))).toBe(false);
  });
});

describe("isTaskReviewStateConflict", () => {
  it("detects a review whose task already left in_review", () => {
    expect(isTaskReviewStateConflict(new ApiError(
      "409 Conflict: task 31a2 is done, expected in_review", 409, null)))
      .toBe(true);
    expect(isTaskReviewStateConflict(new ApiError(
      "task x is closed, expected in_review", 409, null))).toBe(true);
  });

  it("rejects other 409s and non-ApiError values", () => {
    expect(isTaskReviewStateConflict(new ApiError(
      "issue board is not completed", 409, null))).toBe(false);
    expect(isTaskReviewStateConflict(new ApiError(
      "task is done, expected in_review", 500, null))).toBe(false);
    expect(isTaskReviewStateConflict(new Error(
      "task is done, expected in_review"))).toBe(false);
  });
});

function conflict(status: number, detail: unknown): ApiError {
  return new ApiError(`${status} Conflict`, status, detail);
}

describe("parseRevisionConflict", () => {
  it("dedupes blocked steps in the stale message", () => {
    const err = conflict(409, {
      message: "revision conflict",
      impact: {
        classification: "stale",
        safe: false,
        summary: "目标已推进",
        blocked_by: [
          { step_id: "S3", status: "running" },
          { step_id: "S3", status: "running" },
          { step_id: "S4", status: "submitted" },
        ],
      },
    });

    const message = parseRevisionConflict(err);

    expect(message).not.toBeNull();
    expect(message).toContain("S3");
    expect(message!.match(/S3/g)).toHaveLength(1);
    expect(message).toContain("S4");
  });

  it("returns null for non-409 errors", () => {
    const err = conflict(500, {
      impact: { classification: "stale", safe: false, summary: "boom" },
    });

    expect(parseRevisionConflict(err)).toBeNull();
  });

  it("returns null for a 409 without an impact report", () => {
    expect(parseRevisionConflict(conflict(409, { message: "plain conflict" }))).toBeNull();
    expect(parseRevisionConflict(conflict(409, "plain conflict"))).toBeNull();
  });

  it("returns null for non-revision impact classifications", () => {
    const err = conflict(409, {
      impact: { classification: "safe_external", safe: true, summary: "ok" },
    });

    expect(parseRevisionConflict(err)).toBeNull();
  });

  it("names requires_restart blocked steps once, capped at three", () => {
    const err = conflict(409, {
      impact: {
        classification: "requires_restart",
        safe: false,
        summary: "目标或下游步骤正在运行",
        blocked_by: [
          { step_id: "S3" },
          { step_id: "S3" },
          { step_id: "S4" },
          { step_id: "S5" },
          { step_id: "S6" },
        ],
      },
    });

    expect(parseRevisionConflict(err)).toBe(
      "目标/下游步骤正在运行（S3、S4、S5），请等 run 结束后重新预览并提交",
    );
  });
});
