import { describe, expect, it } from "vitest";

import {
  sandboxJobCoordinates,
  sandboxJobTier,
  sandboxPocJobId,
} from "./sandboxJobMeta";

describe("sandboxJobTier", () => {
  it("prefers the canonical sandbox_tier", () => {
    expect(sandboxJobTier({ sandbox_tier: "strict", tier: "standard" }))
      .toBe("strict");
  });

  it("falls back to the legacy tier and then standard", () => {
    expect(sandboxJobTier({ tier: "strict" })).toBe("strict");
    expect(sandboxJobTier({})).toBe("standard");
  });
});

describe("sandboxPocJobId", () => {
  it("returns the typed PoC id", () => {
    expect(sandboxPocJobId({ poc_job_id: "poc_1", kind: "poc", id: "job_1" }))
      .toBe("poc_1");
  });

  it("falls back to the id only for PoC jobs", () => {
    expect(sandboxPocJobId({ kind: "poc", id: "poc_2" })).toBe("poc_2");
    expect(sandboxPocJobId({ kind: "check", id: "chk_1" })).toBeNull();
  });
});

describe("sandboxJobCoordinates", () => {
  it("keeps only coordinates that are present", () => {
    expect(sandboxJobCoordinates({
      workflow_id: "W1",
      slice_id: "S1",
      cycle_id: null,
      loop_item_id: undefined,
      run_id: "R1",
      attempt_id: "R1",
    })).toEqual([
      { key: "workflow_id", label: "workflow", value: "W1" },
      { key: "slice_id", label: "slice", value: "S1" },
      { key: "run_id", label: "run", value: "R1" },
      { key: "attempt_id", label: "attempt", value: "R1" },
    ]);
  });

  it("returns an empty list for Task-level jobs", () => {
    expect(sandboxJobCoordinates({})).toEqual([]);
  });
});
