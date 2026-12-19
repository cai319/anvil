import { describe, expect, it } from "vitest";
import {
  buildWorkflowViewModel,
  cycleDisplayMeta,
  displayStepMeta,
  loopDisplayMeta,
  reworkProgressLabel,
} from "./workflowViewModel";

describe("rework observability in WorkflowViewModel (#496)", () => {
  it("maps rework metadata and monotonic history fields from slices read model", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      loops: [{
        loop_item_id: "L1",
        cycles: ["c1"],
        body: ["implement", "verify"],
        concurrency: "serial",
      }],
      cycles: [{
        cycle_key: "c1",
        loop_item_id: "L1",
        status: "pending",
        slice_count: 2,
        done_count: 0,
        ever_done_count: 1,
        rework_in_progress_count: 1,
        rework_round: 2,
      }],
      slices: [
        {
          step_id: "sl_a",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "implement",
          slice_kind: "loop_body",
          status: "pending",
          rework_in_progress: true,
          rework_round: 2,
          last_cause: "rework_reset",
          rework_count: 1,
          feedback: "请返工",
          ever_done: true,
        },
        {
          step_id: "sl_b",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "verify",
          slice_kind: "loop_body",
          status: "pending",
          rework_in_progress: false,
          rework_round: 0,
          last_cause: null,
          ever_done: false,
        },
      ],
      done_count: 0,
      ever_done_count: 1,
      rework_in_progress_count: 1,
      total_count: 2,
      aggregate_status: "pending",
    }, null);

    expect(view.done_count).toBe(0);
    expect(view.ever_done_count).toBe(1);
    expect(view.rework_in_progress_count).toBe(1);
    const reworkSlice = view.slices.find((s) => s.step_id === "sl_a")!;
    expect(reworkSlice).toMatchObject({
      rework_in_progress: true,
      rework_round: 2,
      last_cause: "rework_reset",
      rework_count: 1,
      feedback: "请返工",
      ever_done: true,
    });
    expect(view.loops[0]).toMatchObject({
      ever_done_count: 1,
      rework_in_progress_count: 1,
      rework_round: 2,
    });
    expect(view.loops[0].cycles[0]).toMatchObject({
      ever_done_count: 1,
      rework_in_progress_count: 1,
      rework_round: 2,
      rework_in_progress: true,
    });
  });

  it("never infers rework from historical feedback or rework_count", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      slices: [
        {
          step_id: "S1",
          slice_kind: "plain",
          status: "approved",
          feedback: "历史评审反馈",
          rework_count: 4,
        },
        {
          step_id: "S2",
          slice_kind: "plain",
          status: "pending",
          feedback: "旧反馈",
          rework_count: 2,
        },
      ],
      done_count: 1,
      total_count: 2,
    }, null);

    for (const slice of view.slices) {
      expect(slice.rework_in_progress).toBe(false);
      expect(slice.rework_round).toBe(0);
      expect(slice.last_cause).toBeNull();
    }
    expect(view.rework_in_progress_count).toBe(0);
    expect(displayStepMeta(view.slices[0]).label).not.toContain("返工");
    expect(displayStepMeta(view.slices[1]).label).toBe("待办");
  });

  it("degrades safely for legacy rows and falls back historical count to done", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      slices: [
        { step_id: "S1", slice_kind: "plain", status: "approved" },
        { step_id: "S2", slice_kind: "plain", status: "pending" },
      ],
      done_count: 1,
      total_count: 2,
    }, null);
    expect(view.done_count).toBe(1);
    expect(view.ever_done_count).toBe(1);
    expect(view.rework_in_progress_count).toBe(0);
    expect(view.slices[0].ever_done).toBe(true);
    expect(view.slices[1].ever_done).toBe(false);
  });

  it("derives monotonic progress and deduplicates repeated approval", () => {
    const base = {
      workflow_id: "W1",
      task_id: "T1",
      loops: [{ loop_item_id: "L1", cycles: ["c1"], concurrency: "serial" }],
      cycles: [{ cycle_key: "c1", loop_item_id: "L1", slice_count: 2 }],
    };
    const approved = buildWorkflowViewModel({
      ...base,
      slices: [
        { step_id: "a", cycle_key: "c1", loop_item_id: "L1", status: "approved", ever_done: true },
        { step_id: "b", cycle_key: "c1", loop_item_id: "L1", status: "approved", ever_done: true },
      ],
    }, null);
    const reworked = buildWorkflowViewModel({
      ...base,
      slices: [
        { step_id: "a", cycle_key: "c1", loop_item_id: "L1", status: "pending",
          rework_in_progress: true, rework_round: 1, last_cause: "rework_reset",
          ever_done: true },
        { step_id: "b", cycle_key: "c1", loop_item_id: "L1", status: "approved", ever_done: true },
      ],
    }, null);
    const reapproved = buildWorkflowViewModel({
      ...base,
      slices: [
        { step_id: "a", cycle_key: "c1", loop_item_id: "L1", status: "approved", ever_done: true },
        { step_id: "b", cycle_key: "c1", loop_item_id: "L1", status: "approved", ever_done: true },
      ],
    }, null);

    expect(approved.done_count).toBe(2);
    expect(approved.ever_done_count).toBe(2);
    expect(reworked.done_count).toBe(1);
    expect(reworked.ever_done_count).toBe(2);
    expect(reapproved.done_count).toBe(2);
    expect(reapproved.ever_done_count).toBe(2);
  });

  it("shows rework meta on pending slices and cycles but not plain pending", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      loops: [{
        loop_item_id: "L1",
        cycles: ["c1"],
        body: ["implement"],
        concurrency: "serial",
      }],
      cycles: [{
        cycle_key: "c1",
        loop_item_id: "L1",
        status: "pending",
        slice_count: 1,
        rework_in_progress_count: 1,
        rework_round: 2,
      }],
      slices: [{
        step_id: "L1.c1.implement",
        cycle_key: "c1",
        loop_item_id: "L1",
        logical_step_id: "implement",
        slice_kind: "loop_body",
        status: "pending",
        rework_in_progress: true,
        rework_round: 2,
        last_cause: "rework_reset",
        ever_done: true,
      }],
    }, null);

    expect(displayStepMeta(view.slices[0]).label).toBe("返工中 · 第 2 轮");
    expect(reworkProgressLabel(2)).toBe("返工中 · 第 2 轮");
    expect(reworkProgressLabel(0)).toBe("返工中");
    expect(cycleDisplayMeta(view.cycles[0]).label).toBe("返工中 · 第 2 轮");
    expect(loopDisplayMeta(view.loops[0]).label).toBe("返工中 · 第 2 轮");
  });
});
