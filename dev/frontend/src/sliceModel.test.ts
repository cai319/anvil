import { describe, expect, it } from "vitest";
import {
  CYCLE_TERM,
  SLICE_TERM,
  aggregateSliceStatus,
  cycleGroupLabel,
  groupSlicesByCycle,
  groupSlicesByLoop,
  parseSlicesResponse,
  sliceBlockLabel,
  sliceCycleKey,
  sliceKindOf,
  type SliceView,
} from "./sliceModel";

function slice(overrides: Partial<SliceView> & { step_id: string }): SliceView {
  return { status: "pending", ...overrides };
}

describe("parseSlicesResponse", () => {
  it("defaults missing collections for legacy/partial payloads", () => {
    const parsed = parseSlicesResponse({ workflow_id: "W1", task_id: "T1" });
    expect(parsed.workflow_id).toBe("W1");
    expect(parsed.loops).toEqual([]);
    expect(parsed.cycles).toEqual([]);
    expect(parsed.slices).toEqual([]);
  });

  it("keeps the server-computed progress summary", () => {
    const parsed = parseSlicesResponse({
      workflow_id: "W1", task_id: "T1",
      done_count: 2, total_count: 3, aggregate_status: "approved",
    });
    expect(parsed.done_count).toBe(2);
    expect(parsed.total_count).toBe(3);
    expect(parsed.aggregate_status).toBe("approved");
  });

  it("drops non-object slice entries instead of crashing the view", () => {
    const parsed = parseSlicesResponse({
      workflow_id: "W1",
      task_id: "T1",
      slices: [{ step_id: "S1", status: "running" }, null, "bad"],
    });
    expect(parsed.slices.map((s) => s.step_id)).toEqual(["S1"]);
  });
});

describe("slice selectors", () => {
  it("uses cycle_key, then the step itself", () => {
    expect(sliceCycleKey(slice({ step_id: "A.execute", cycle_key: "A" }))).toBe("A");
    expect(sliceCycleKey(slice({ step_id: "S1" }))).toBe("S1");
  });

  it("normalises slice kind for legacy rows", () => {
    expect(sliceKindOf(slice({ step_id: "S1", slice_kind: "loop_body" }))).toBe("loop_body");
    expect(sliceKindOf(slice({ step_id: "S1" }))).toBe("plain");
    expect(sliceKindOf(slice({ step_id: "S1", loop_id: "L1" }))).toBe("loop_body");
  });

  it("aggregates cycle status by priority and counts done blocks", () => {
    expect(aggregateSliceStatus(["approved", "skipped"])).toBe("approved");
    expect(aggregateSliceStatus(["approved", "running"])).toBe("running");
    expect(aggregateSliceStatus(["running", "failed"])).toBe("failed");
    expect(aggregateSliceStatus(["pending", "submitted"])).toBe("submitted");
    expect(aggregateSliceStatus([])).toBe("pending");
  });
});

describe("groupSlicesByCycle", () => {
  it("groups slice rows into cycles and counts blocks", () => {
    const cycles = groupSlicesByCycle([
      slice({ step_id: "A.scope", cycle_key: "A", title: "认证", status: "approved" }),
      slice({ step_id: "A.verify", cycle_key: "A", status: "running" }),
      slice({ step_id: "B.scope", cycle_key: "B", title: "支付" }),
    ]);

    expect(cycles.map((c) => c.cycle_key)).toEqual(["A", "B"]);
    expect(cycles[0]).toMatchObject({
      title: "认证",
      slice_count: 2,
      done_count: 1,
      status: "running",
      pending_decision_count: 0,
    });
    expect(cycles[1]).toMatchObject({
      slice_count: 1,
      done_count: 0,
      status: "pending",
    });
  });

  it("counts pending decisions and keeps legacy slices readable", () => {
    const cycles = groupSlicesByCycle([
      slice({ step_id: "S1", status: "submitted", pending_decision_id: "D1" }),
      slice({ step_id: "S2", status: "submitted", pending_decision_id: "D2" }),
    ]);
    expect(cycles).toHaveLength(2);
    expect(cycles[0].pending_decision_count).toBe(1);
    expect(cycles[1].pending_decision_count).toBe(1);
  });
});

describe("groupSlicesByLoop", () => {
  it("aggregates cycles, body steps and concurrency for a loop", () => {
    const loops = groupSlicesByLoop([
      slice({ step_id: "L1.a.implement", cycle_key: "a", loop_id: "L1",
        body_step_id: "implement", status: "approved" }),
      slice({ step_id: "L1.a.test", cycle_key: "a", loop_id: "L1",
        body_step_id: "test", status: "running" }),
      slice({ step_id: "L1.b.implement", cycle_key: "b", loop_id: "L1",
        body_step_id: "implement", status: "pending" }),
    ]);

    expect(loops).toHaveLength(1);
    expect(loops[0]).toMatchObject({
      loop_id: "L1",
      cycles: ["a", "b"],
      body: ["implement", "test"],
      concurrency: "serial",
      slice_count: 3,
      done_count: 1,
      status: "running",
    });
  });

  it("returns no loops for legacy rows without loop_id", () => {
    expect(groupSlicesByLoop([
      slice({ step_id: "S1", cycle_key: "S1" }),
    ])).toEqual([]);
  });
});

describe("terminology labels", () => {
  it("uses cycle group and slice block vocabulary", () => {
    expect(CYCLE_TERM).toBe("迭代");
    expect(SLICE_TERM).toBe("块");
    expect(cycleGroupLabel(0, "认证")).toBe("1. 认证");
    expect(cycleGroupLabel(1)).toBe("迭代 2");
    expect(sliceBlockLabel({ done_count: 2, slice_count: 3 })).toBe("2/3 块");
  });
});
