import { describe, expect, it } from "vitest";
import type { Workflow } from "../../api/client";
import type { WorkflowSlices } from "../../api/workflows";
import { step } from "../../testUtils";
import { buildTaskDetailWorkflowViewModel } from "./taskWorkflowViewModel";

function workflow(id = "W1"): Workflow {
  return {
    id,
    task_id: "T1",
    status: "running",
    created_at: "2026-12-15T00:00:00Z",
    updated_at: "2026-12-15T00:00:00Z",
    steps: [
      step({ step_id: "S1", title: "实现", status: "running" }),
      step({ step_id: "S2", title: "验证", status: "pending" }),
    ],
  } as unknown as Workflow;
}

function slices(workflowId = "W1"): WorkflowSlices {
  return {
    workflow_id: workflowId,
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      kind: "delivery",
      parent_loop_item_id: null,
      depth: 0,
      status: "running",
      cycles: ["c1"],
      body: ["implement"],
      concurrency: "parallel",
      slice_count: 1,
      done_count: 0,
      pending_decision_count: 0,
    }],
    cycles: [{
      cycle_key: "c1",
      title: "认证",
      loop_item_id: "L1",
      status: "running",
      slice_count: 1,
      done_count: 0,
      pending_decision_count: 0,
      delivers: ["登录"],
      acceptance: ["刷新保持登录"],
      entry: [],
      blocked_by: [],
      phase: null,
    }],
    slices: [{
      step_id: "L1.c1.implement",
      title: "实现",
      role_slug: "dev",
      cycle_key: "c1",
      loop_item_id: "L1",
      logical_step_id: "implement",
      parent_slice_id: null,
      slice_kind: "loop_body",
      slice_index: 0,
      status: "running",
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
    }] as unknown as WorkflowSlices["slices"],
    done_count: 0,
    total_count: 1,
    aggregate_status: "running",
    waiting_for_human: true,
    waiting_reason: "decision_pending",
    waiting_since: "2026-12-15T01:00:00Z",
  };
}

describe("buildTaskDetailWorkflowViewModel", () => {
  it("returns null until a workflow is available", () => {
    expect(buildTaskDetailWorkflowViewModel(null, slices())).toBeNull();
    expect(buildTaskDetailWorkflowViewModel(null, null)).toBeNull();
  });

  it("builds slices-first once the slices response matches the displayed workflow", () => {
    const view = buildTaskDetailWorkflowViewModel(workflow("W1"), slices("W1"));
    expect(view?.source).toBe("slices");
    expect(view?.workflow_id).toBe("W1");
    expect(view?.loops[0]).toMatchObject({
      loop_id: "L1",
      kind: "delivery",
      concurrency: "parallel",
      status: "running",
    });
    expect(view?.loops[0].cycles[0].phase).toBeNull();
    expect(view?.waiting_for_human).toBe(true);
    expect(view?.waiting_reason).toBe("decision_pending");
    expect(view?.loops[0].slices[0]).toMatchObject({
      step_id: "L1.c1.implement",
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
    });
  });

  it("ignores slices belonging to another workflow and falls back to steps", () => {
    const view = buildTaskDetailWorkflowViewModel(workflow("W1"), slices("W-OLD"));
    expect(view?.source).toBe("steps");
    expect(view?.loops).toEqual([]);
    expect(view?.standalone.map((slice) => slice.step_id)).toEqual(["S1", "S2"]);
    expect(view?.status).toBe("running");
  });

  it("falls back to steps when slices are not loaded yet", () => {
    const view = buildTaskDetailWorkflowViewModel(workflow("W1"), null);
    expect(view?.source).toBe("steps");
    expect(view?.total_count).toBe(2);
  });

  it("is deterministic for identical inputs", () => {
    const wf = workflow("W1");
    const sl = slices("W1");
    const first = buildTaskDetailWorkflowViewModel(wf, sl);
    const second = buildTaskDetailWorkflowViewModel(wf, sl);
    expect(first).toEqual(second);
  });

  it("scopes execution read models to the displayed workflow", () => {
    const wf = workflow("W1");
    const sl = slices("W1");
    const cycles = {
      workflow_id: "W1",
      cycles: [{
        cycle_id: "cyc_1", cycle_key: "c1", loop_item_id: "L1",
        title: "认证", state: "published", status: "running",
        slice_count: 1, done_count: 0, entry_slice_id: "L1.c1.implement",
        entry_logical_step_id: "implement", delivers: [], acceptance: [],
        entry: [], blocked_by: [],
      }],
      loops: [],
      total: 1,
    };
    const executionSlices = {
      workflow_id: "W1",
      slices: [{
        slice_id: "L1.c1.implement", step_id: "L1.c1.implement",
        logical_step_id: "implement", cycle_id: "cyc_1", cycle_key: "c1",
        loop_item_id: "L1", is_entry_slice: true, status: "running",
        role_slug: "dev", title: "实现", slice_kind: "loop_slice",
        slice_index: 0, depends_on: [], cycle_blocked_by: [],
      }],
      total: 1,
    };

    const matched = buildTaskDetailWorkflowViewModel(wf, sl, {
      cycles, slices: executionSlices,
    });
    expect(matched?.execution.cycles[0].cycleId).toBe("cyc_1");
    expect(matched?.execution.cycles[0].slices[0]).toMatchObject({
      pendingDecisionId: null,
      waitingForHuman: true,
      waitingReason: "decision_pending",
    });

    const stale = buildTaskDetailWorkflowViewModel(wf, sl, {
      cycles: { ...cycles, workflow_id: "W-OLD" },
      slices: { ...executionSlices, workflow_id: "W-OLD" },
    });
    expect(stale?.execution.cycles).toEqual([]);
    expect(stale?.execution.standalone).toEqual([]);
  });
});
