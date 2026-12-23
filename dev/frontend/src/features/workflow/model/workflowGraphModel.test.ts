import { describe, expect, it } from "vitest";
import type { TaskChild } from "../../../app/api";
import type { WorkflowViewModel } from "./workflowViewModel";
import {
  LOOP_NODE_H, NODE_H, NODE_W, buildVisualModel, computeLayers, fitNodeTitle,
  layoutWorkflowGraph, nodeHeight, nodeTitleClass,
} from "./workflowGraphModel";

function slice(stepId: string, dependsOn: string[] = [], extra: Record<string, unknown> = {}) {
  return {
    slice_id: stepId,
    step_id: stepId,
    title: stepId,
    role_slug: "dev",
    cycle_key: stepId,
    loop_item_id: null,
    logical_step_id: null,
    slice_kind: "plain",
    slice_index: 0,
    status: "pending",
    pending_decision_id: null,
    run_id: null,
    subagent_hint: false,
    step: {
      step_id: stepId,
      title: stepId,
      depends_on: dependsOn,
      ...extra,
    },
  };
}

function viewModel(extra: Record<string, unknown> = {}): WorkflowViewModel {
  const slices = [slice("s1"), slice("s2", ["s1"]), slice("s3", ["s1"])];
  return {
    workflow_id: "W1",
    task_id: "T1",
    source: "slices",
    status: "pending",
    status_meta: {},
    done_count: 0,
    total_count: 3,
    pending_decision_count: 0,
    waiting_for_human: false,
    waiting_reason: null,
    waiting_since: null,
    loops: [],
    cycles: [],
    standalone: slices,
    slices,
    status_counts: {},
    list_entries: [],
    execution: {},
    ...extra,
  } as unknown as WorkflowViewModel;
}

describe("workflowGraphModel", () => {
  it("layers dependencies left to right and marks parallel layers", () => {
    const layout = layoutWorkflowGraph(viewModel());
    expect(layout.visualNodes.map((n) => n.id)).toEqual(["step:s1", "step:s2", "step:s3"]);
    expect(computeLayers(layout.visualNodes)).toEqual(new Map([
      ["step:s1", 0], ["step:s2", 1], ["step:s3", 1],
    ]));
    expect(layout.positions.get("step:s1")?.x).toBe(32);
    expect(layout.positions.get("step:s2")?.x).toBe(32 + NODE_W + 64);
    expect(layout.positions.get("step:s2")?.y).not.toBe(layout.positions.get("step:s3")?.y);
    expect(layout.parallelLayers).toEqual([1]);
    expect(layout.edges).toHaveLength(2);
    expect(layout.edges[0]).toMatchObject({ from: "step:s1", to: "step:s2" });
  });

  it("lays out delegation chips beneath their parent steps", () => {
    const child = {
      relation_type: "delegation",
      task_id: "T2",
      title: "子任务",
      status: "in_progress",
      parent_step_id: "s1",
      created_at: "2026-12-01T00:00:00Z",
    } as unknown as TaskChild;
    const layout = layoutWorkflowGraph(viewModel(), [child]);
    expect(layout.chips).toHaveLength(1);
    expect(layout.chips[0].parentVisualId).toBe("step:s1");
    expect(layout.chips[0].tone).toBe("orange");
    expect(layout.delegEdges).toHaveLength(1);
    expect(layout.height).toBeGreaterThan(layout.laneTop);
  });

  it("builds rework edges for decision reject targets", () => {
    const vm = viewModel();
    vm.standalone[2].step = {
      ...vm.standalone[2].step!,
      kind: "decision",
      on_reject: ["s1"],
    } as never;
    vm.slices = vm.standalone;
    const layout = layoutWorkflowGraph(vm);
    expect(layout.rejectEdges).toHaveLength(1);
    expect(layout.rejectEdges[0].x1).toBeGreaterThan(0);
  });

  it("keeps cycle protection in computeLayers", () => {
    const nodes = [
      { id: "a", kind: "step", slice: slice("a"), deps: ["b"] },
      { id: "b", kind: "step", slice: slice("b"), deps: ["a"] },
    ] as Parameters<typeof computeLayers>[0];
    expect(() => computeLayers(nodes)).not.toThrow();
    expect(computeLayers(nodes).size).toBe(2);
  });

  it("truncates long titles and selects title density classes", () => {
    expect(fitNodeTitle("短标题")).toBe("短标题");
    expect(fitNodeTitle("a".repeat(60))).toBe(`${"a".repeat(56)}…`);
    expect(nodeTitleClass("a".repeat(30))).toBe("");
    expect(nodeTitleClass("a".repeat(40))).toBe("is-medium");
    expect(nodeTitleClass("a".repeat(50))).toBe("is-compact");
  });

  it("collapses loop slices into loop nodes", () => {
    const loop = {
      loop_item_id: "L1", kind: null, kind_label: "", parent_loop_item_id: null, depth: 0,
      status: "pending", status_meta: {}, body: [], concurrency: "serial",
      concurrency_label: "串行", parallel: false, slice_count: 1, done_count: 0,
      pending_decision_count: 0, cycles: [], slices: [], waiting_for_human: false,
      waiting_reason: null, waiting_since: null, current_cycle: null,
      current_slice: null, current_phase: "", current_progress: "0/0",
      total_cycles: 0, done_cycles: 0, total_steps: 0, done_steps: 0,
      subagent_count: 0, graph_deps: [],
    };
    const loopSlice = { ...slice("L1.c1.exec"), loop_item_id: "L1", slice_kind: "loop_body" };
    const vm = viewModel({
      loops: [loop],
      slices: [loopSlice],
      standalone: [],
    });
    const nodes = buildVisualModel(vm);
    expect(nodes).toHaveLength(1);
    expect(nodes[0].kind).toBe("loop");
    expect(nodes[0].id).toBe("loop:L1");
    expect(nodeHeight(nodes[0])).toBe(NODE_H);
    const busy = buildVisualModel(viewModel({
      loops: [{ ...loop, pending_decision_count: 2 }], slices: [loopSlice], standalone: [],
    }));
    expect(nodeHeight(busy[0])).toBe(LOOP_NODE_H);
    expect(LOOP_NODE_H).toBeGreaterThan(NODE_H);
  });
});
