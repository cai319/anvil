import { describe, expect, it } from "vitest";
import { ApiError } from "../api/errors";
import { classifyActionFailure } from "./actionOutcomes";

function apiError(status: number, message: string, detail: unknown = message): ApiError {
  return new ApiError(`${status} Error: ${message}`, status, detail);
}

function timeoutError(): Error {
  const error = new Error("请求超时");
  error.name = "TimeoutError";
  return error;
}

describe("classifyActionFailure", () => {
  it("maps revision conflicts to the recoverable preview notice", () => {
    const failure = classifyActionFailure(apiError(409, "stale revision", {
      impact: { classification: "stale", summary: "changed", safe: false },
    }));
    expect(failure.kind).toBe("revision_conflict");
    expect(failure.notice).toContain("重新预览");
    expect(failure.ambiguous).toBe(false);
  });

  it("maps issue-board 409 conflicts to the board block with task context", () => {
    const failure = classifyActionFailure(
      apiError(409, "issue board is not ready"),
      { taskId: "T-1" },
    );
    expect(failure.kind).toBe("issue_board_conflict");
    expect(failure.boardBlockTaskId).toBe("T-1");
    expect(failure.notice).toContain("问题板");
  });

  it("maps review-state 409 conflicts to a refresh notice, not an error", () => {
    const failure = classifyActionFailure(
      apiError(409, "expected in_review"),
      { taskId: "T-1" },
    );
    expect(failure.kind).toBe("task_review_state_conflict");
    expect(failure.notice).toContain("已不在待评审状态");
    expect(failure.severity).toBe("notice");
  });

  it("explains non-dismissible todos without claiming a concurrent change", () => {
    const failure = classifyActionFailure(
      apiError(409, "only blocker escalation todos can be dismissed"));
    expect(failure.message).toContain("不能直接关闭");
    expect(failure.retryable).toBe(false);
    expect(failure.ambiguous).toBe(false);
  });

  it("points to the offending review item in a proposal conflict", () => {
    const failure = classifyActionFailure(apiError(409, "quality_review_plan[1] 重复安排同一事项，请合并"));
    expect(failure.notice).toBe("决策与复核第 2 项 重复安排同一事项，请合并");
    expect(failure.ambiguous).toBe(false);
  });

  it("maps any other 409 to an explicit concurrent-conflict outcome", () => {
    const failure = classifyActionFailure(
      apiError(409, "decision was already answered"),
    );
    expect(failure.kind).toBe("conflict");
    expect(failure.severity).toBe("notice");
    expect(failure.ambiguous).toBe(true);
    expect(failure.notice).toContain("冲突");
    expect(failure.notice).toContain("刷新");
  });

  it("reports timeouts as ambiguous with a refresh-before-retry instruction", () => {
    const failure = classifyActionFailure(timeoutError());
    expect(failure.kind).toBe("timeout");
    expect(failure.ambiguous).toBe(true);
    expect(failure.message).toContain("超时");
    expect(failure.message).toContain("结果未知");
    expect(failure.message).toContain("刷新");
  });

  it("treats 408/504 API responses as timeouts", () => {
    expect(classifyActionFailure(apiError(408, "timeout")).kind).toBe("timeout");
    expect(classifyActionFailure(apiError(504, "gateway timeout")).kind).toBe("timeout");
  });

  it("does not misreport a user abort as a failure", () => {
    const abort = new Error("aborted");
    abort.name = "AbortError";
    const failure = classifyActionFailure(abort);
    expect(failure.kind).toBe("aborted");
    expect(failure.severity).toBe("silent");
    expect(failure.ambiguous).toBe(false);
  });

  it("keeps generic errors explicit", () => {
    const failure = classifyActionFailure(new Error("boom"));
    expect(failure.kind).toBe("error");
    expect(failure.severity).toBe("error");
    expect(failure.message).toContain("boom");
  });
});
