import { describe, expect, it } from "vitest";
import {
  CYCLE_TERM,
  SLICE_TERM,
  cycleGroupLabel,
  sliceBlockLabel,
} from "./sliceModel";
import {
  aggregateWorkflowStatus,
  buildWorkflowViewModel,
} from "./workflowViewModel";

describe("slices read model into the single view model", () => {
  it("defaults missing collections for legacy/partial payloads", () => {
    const view = buildWorkflowViewModel(
      { workflow_id: "W1", task_id: "T1", loops: [], cycles: [], slices: [] },
      { id: "W1", task_id: "T1", steps: [] },
    );
    expect(view.workflow_id).toBe("W1");
    expect(view.task_id).toBe("T1");
    expect(view.loops).toEqual([]);
    expect(view.cycles).toEqual([]);
    expect(view.slices).toEqual([]);
  });

  it("keeps the server-computed progress summary", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1", task_id: "T1",
      done_count: 2, total_count: 3, aggregate_status: "approved",
      slices: [{ step_id: "S1", status: "approved" }],
    }, { id: "W1", task_id: "T1", steps: [] });
    expect(view.done_count).toBe(2);
    expect(view.total_count).toBe(3);
    expect(view.status).toBe("approved");
  });

  it("drops non-object slice entries instead of crashing the view", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      slices: [{ step_id: "S1", status: "running" }, null, "bad"],
    } as never, { id: "W1", task_id: "T1", steps: [] });
    expect(view.slices.map((s) => s.step_id)).toEqual(["S1"]);
  });
});

describe("slice selectors", () => {
  it("uses cycle_key, then the step itself", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1", task_id: "T1",
      slices: [
        { step_id: "A.execute", cycle_key: "A", status: "pending" },
        { step_id: "S1", status: "pending" },
      ],
    }, { id: "W1", task_id: "T1", steps: [] });
    expect(view.slices.map((s) => s.cycle_key)).toEqual(["A", "S1"]);
  });

  it("normalises slice kind for legacy rows", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1", task_id: "T1",
      loops: [{ loop_item_id: "L1" }],
      slices: [
        { step_id: "S1", slice_kind: "loop_body", status: "pending" },
        { step_id: "S2", status: "pending" },
        { step_id: "S3", loop_item_id: "L1", status: "pending" },
      ],
    }, { id: "W1", task_id: "T1", steps: [] });
    const kinds = new Map(view.slices.map((s) => [s.step_id, s.slice_kind]));
    expect(kinds.get("S1")).toBe("loop_body");
    expect(kinds.get("S2")).toBe("plain");
    expect(kinds.get("S3")).toBe("loop_body");
  });

  it("aggregates cycle status by priority and counts done blocks", () => {
    expect(aggregateWorkflowStatus(["approved", "skipped"])).toBe("approved");
    expect(aggregateWorkflowStatus(["approved", "running"])).toBe("running");
    expect(aggregateWorkflowStatus(["running", "failed"])).toBe("failed");
    expect(aggregateWorkflowStatus(["pending", "submitted"])).toBe("submitted");
    expect(aggregateWorkflowStatus([])).toBe("pending");
  });
});

describe("groupSlicesByCycle", () => {
  it("groups slice rows into cycles and counts blocks", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1", task_id: "T1",
      cycles: [
        { cycle_key: "A", title: "认证" },
        { cycle_key: "B", title: "支付" },
      ],
      slices: [
        { step_id: "A.scope", cycle_key: "A", title: "认证", status: "approved" },
        { step_id: "A.verify", cycle_key: "A", title: "认证", status: "running" },
        { step_id: "B.scope", cycle_key: "B", title: "支付", status: "pending" },
      ],
    }, { id: "W1", task_id: "T1", steps: [] });

    const cycles = view.cycles;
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
    const view = buildWorkflowViewModel({
      workflow_id: "W1", task_id: "T1",
      cycles: [
        { cycle_key: "S1" },
        { cycle_key: "S2" },
      ],
      slices: [
        { step_id: "S1", status: "submitted", pending_decision_id: "D1" },
        { step_id: "S2", status: "submitted", pending_decision_id: "D2" },
      ],
    }, { id: "W1", task_id: "T1", steps: [] });
    expect(view.cycles).toHaveLength(2);
    expect(view.cycles[0].pending_decision_count).toBe(1);
    expect(view.cycles[1].pending_decision_count).toBe(1);
  });
});

describe("groupSlicesByLoop", () => {
  it("aggregates cycles, body steps and concurrency for a loop", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1", task_id: "T1",
      loops: [{
        loop_item_id: "L1", concurrency: "serial",
        body: ["implement", "test"], cycles: ["a", "b"],
      }],
      cycles: [
        { cycle_key: "a", loop_item_id: "L1" },
        { cycle_key: "b", loop_item_id: "L1" },
      ],
      slices: [
        { step_id: "L1.a.implement", cycle_key: "a", loop_item_id: "L1",
          logical_step_id: "implement", status: "approved" },
        { step_id: "L1.a.test", cycle_key: "a", loop_item_id: "L1",
          logical_step_id: "test", status: "running" },
        { step_id: "L1.b.implement", cycle_key: "b", loop_item_id: "L1",
          logical_step_id: "implement", status: "pending" },
      ],
    }, { id: "W1", task_id: "T1", steps: [] });

    expect(view.loops).toHaveLength(1);
    expect(view.loops[0]).toMatchObject({
      loop_item_id: "L1",
      body: ["implement", "test"],
      concurrency: "serial",
      slice_count: 3,
      done_count: 1,
      status: "running",
    });
    expect(view.loops[0].cycles.map((c) => c.cycle_key)).toEqual(["a", "b"]);
    expect(view.loops[0].slices.map((s) => s.logical_step_id))
      .toEqual(["implement", "test", "implement"]);
  });

  it("returns no loops for legacy rows without loop_id", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1", task_id: "T1",
      slices: [{ step_id: "S1", cycle_key: "S1" }],
    }, { id: "W1", task_id: "T1", steps: [] });
    expect(view.loops).toEqual([]);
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
