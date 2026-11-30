import { describe, expect, expectTypeOf, it } from "vitest";
import { normalizeWorkflowStatus, workflowStatusLabel, type WorkflowStatus } from "./workflowStatus";

describe("workflow status vocabulary", () => {
  it("labels the real workflow states", () => {
    expect(normalizeWorkflowStatus("running")).toBe("running");
    expect(normalizeWorkflowStatus("done")).toBe("done");
    expect(normalizeWorkflowStatus("terminated")).toBe("terminated");
    expect(workflowStatusLabel("running", "in_progress")).toBe("推进中");
    expect(workflowStatusLabel("done", "done")).toBe("已完成");
    expect(workflowStatusLabel("done", "in_review")).toBe("已完成 · 等待最终评审");
    expect(workflowStatusLabel("terminated", "closed")).toBe("已终止 · 历史执行");
  });

  it("treats the non-existent failed status as terminated", () => {
    expect(normalizeWorkflowStatus("failed")).toBe("terminated");
    expect(workflowStatusLabel("failed", "closed")).toBe("已终止 · 历史执行");
    expect(workflowStatusLabel("failed", "closed")).not.toContain("失败");
  });

  it("falls back to terminated for unknown or missing statuses", () => {
    expect(normalizeWorkflowStatus("bogus")).toBe("terminated");
    expect(normalizeWorkflowStatus(null)).toBe("terminated");
    expect(normalizeWorkflowStatus(undefined)).toBe("terminated");
  });

  it("exposes a workflow status type without failed", () => {
    expectTypeOf<WorkflowStatus>().toEqualTypeOf<"running" | "done" | "terminated">();
  });
});
