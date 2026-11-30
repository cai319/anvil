import { describe, expect, it } from "vitest";
import { ApiError, parseRevisionConflict } from "./errors";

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
