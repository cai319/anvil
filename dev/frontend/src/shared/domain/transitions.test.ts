import { describe, expect, it } from "vitest";
import {
  SLICE_TRANSITIONS,
  aggregateSliceStatus,
  canTransitionSlice,
  isActiveSliceStatus,
  isDoneSliceStatus,
  isFailedSliceStatus,
  isRunActiveStatus,
  isTerminalCycleStatus,
  isTerminalSliceStatus,
  isTerminalTaskStatus,
  isTerminalWorkflowStatus,
  nextSliceStatuses,
} from "./transitions";

/**
 * #488: one transition/aggregation table for persisted statuses, aligned with
 * backend `workflow_state` / `slice_state` / `workflow_definition` writes.
 */
describe("slice completion and terminal predicates", () => {
  it("treats approved and skipped as done/terminal", () => {
    expect(isDoneSliceStatus("approved")).toBe(true);
    expect(isDoneSliceStatus("skipped")).toBe(true);
    for (const status of ["pending", "running", "submitted", "rejected", "failed"]) {
      expect(isDoneSliceStatus(status)).toBe(false);
      expect(isTerminalSliceStatus(status)).toBe(false);
    }
    expect(isTerminalSliceStatus("approved")).toBe(true);
    expect(isTerminalSliceStatus("skipped")).toBe(true);
  });

  it("rejects unknown or missing statuses", () => {
    expect(isDoneSliceStatus(undefined)).toBe(false);
    expect(isDoneSliceStatus("bogus")).toBe(false);
    expect(isTerminalSliceStatus(null)).toBe(false);
  });
});

describe("slice transition table", () => {
  it("declares outgoing transitions for every persisted slice status", () => {
    expect(Object.keys(SLICE_TRANSITIONS)).toEqual([
      "pending",
      "running",
      "submitted",
      "rejected",
      "failed",
      "approved",
      "skipped",
    ]);
  });

  it("matches the backend write paths for each status", () => {
    expect(SLICE_TRANSITIONS.pending).toEqual(["running", "submitted", "failed", "skipped"]);
    expect(SLICE_TRANSITIONS.running).toEqual(["submitted", "approved", "failed"]);
    expect(SLICE_TRANSITIONS.submitted).toEqual(["approved", "rejected", "failed", "pending"]);
    expect(SLICE_TRANSITIONS.rejected).toEqual(["pending", "skipped"]);
    expect(SLICE_TRANSITIONS.failed).toEqual(["pending"]);
    expect(SLICE_TRANSITIONS.approved).toEqual([]);
    expect(SLICE_TRANSITIONS.skipped).toEqual([]);
  });

  it("answers canTransitionSlice / nextSliceStatuses consistently", () => {
    expect(canTransitionSlice("pending", "running")).toBe(true);
    expect(canTransitionSlice("pending", "approved")).toBe(false);
    expect(canTransitionSlice("running", "submitted")).toBe(true);
    expect(canTransitionSlice("submitted", "approved")).toBe(true);
    expect(canTransitionSlice("failed", "pending")).toBe(true);
    expect(canTransitionSlice("approved", "pending")).toBe(false);
    expect(canTransitionSlice("bogus", "running")).toBe(false);
    expect(nextSliceStatuses("failed")).toEqual(["pending"]);
    expect(nextSliceStatuses("bogus")).toEqual([]);
  });
});

describe("slice activity/failure predicates", () => {
  it("classifies active and failed slice statuses in one place", () => {
    expect(isActiveSliceStatus("running")).toBe(true);
    expect(isActiveSliceStatus("submitted")).toBe(true);
    expect(isActiveSliceStatus("rejected")).toBe(true);
    expect(isActiveSliceStatus("failed")).toBe(true);
    expect(isActiveSliceStatus("pending")).toBe(false);
    expect(isActiveSliceStatus("approved")).toBe(false);
    expect(isFailedSliceStatus("failed")).toBe(true);
    expect(isFailedSliceStatus("rejected")).toBe(true);
    expect(isFailedSliceStatus("running")).toBe(false);
    expect(isFailedSliceStatus(null)).toBe(false);
  });
});

describe("workflow/task/cycle/run predicates", () => {
  it("matches persisted terminal workflow and task statuses", () => {
    expect(isTerminalWorkflowStatus("done")).toBe(true);
    expect(isTerminalWorkflowStatus("terminated")).toBe(true);
    expect(isTerminalWorkflowStatus("running")).toBe(false);
    expect(isTerminalTaskStatus("done")).toBe(true);
    expect(isTerminalTaskStatus("closed")).toBe(true);
    expect(isTerminalTaskStatus("in_review")).toBe(false);
  });

  it("treats published/rejected cycles and finished runs correctly", () => {
    expect(isTerminalCycleStatus("rejected")).toBe(true);
    expect(isTerminalCycleStatus("published")).toBe(false);
    expect(isTerminalCycleStatus("planned")).toBe(false);
    expect(isRunActiveStatus("running")).toBe(true);
    expect(isRunActiveStatus("suspended")).toBe(true);
    expect(isRunActiveStatus("completed")).toBe(false);
    expect(isRunActiveStatus("failed")).toBe(false);
  });
});

describe("aggregateSliceStatus matches backend slice_state.aggregate_status", () => {
  it("uses priority failed > rejected > running > submitted > all done > pending", () => {
    expect(aggregateSliceStatus(["approved", "pending"])).toBe("pending");
    expect(aggregateSliceStatus(["approved", "skipped"])).toBe("approved");
    expect(aggregateSliceStatus(["approved", "submitted"])).toBe("submitted");
    expect(aggregateSliceStatus(["submitted", "running"])).toBe("running");
    expect(aggregateSliceStatus(["running", "rejected"])).toBe("rejected");
    expect(aggregateSliceStatus(["rejected", "failed"])).toBe("failed");
    expect(aggregateSliceStatus([])).toBe("pending");
  });

  it("treats nullish entries as pending like backend slice_state.progress", () => {
    expect(aggregateSliceStatus([null, undefined, "approved", "skipped"])).toBe("pending");
  });
});
