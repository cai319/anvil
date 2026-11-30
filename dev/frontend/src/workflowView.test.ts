import { describe, expect, it } from "vitest";
import type { WorkflowStep } from "./api/client";
import {
  concurrencyLabel,
  loopConcurrencyEntries,
  loopKindLabel,
  missingCriteriaSlices,
  sliceCriteriaRows,
  toWorkflowView,
} from "./workflowView";

function step(o: Partial<WorkflowStep> & { step_id: string }): WorkflowStep {
  return {
    status: "pending",
    title: o.step_id,
    depends_on: [],
    acceptance: [],
    ...o,
  } as unknown as WorkflowStep;
}

describe("toWorkflowView with a slices read model", () => {
  it("groups slices into cycles and loops and exposes parallel concurrency", () => {
    const view = toWorkflowView({
      workflow_id: "W1",
      task_id: "T1",
      loops: [{
        loop_id: "L1",
        parent_loop_id: null,
        depth: 0,
        status: "running",
        cycles: ["c1", "c2"],
        body: ["implement", "test"],
        concurrency: "parallel",
        slice_count: 4,
        done_count: 1,
        pending_decision_count: 0,
      }],
      cycles: [
        {
          cycle_key: "c1", title: "认证", loop_id: "L1", status: "running",
          slice_count: 2, done_count: 1, pending_decision_count: 0,
          delivers: ["登录可选单点"], acceptance: ["刷新后登录态保持"],
        },
        {
          cycle_key: "c2", title: "支付", loop_id: "L1", status: "pending",
          slice_count: 2, done_count: 0, pending_decision_count: 0,
          blocked_by: ["c1"],
        },
      ],
      slices: [
        {
          step_id: "L1.c1.implement", cycle_key: "c1", loop_id: "L1",
          body_step_id: "implement", slice_kind: "loop_body", status: "approved",
        },
        {
          step_id: "L1.c1.test", cycle_key: "c1", loop_id: "L1",
          body_step_id: "test", slice_kind: "loop_body", status: "running",
        },
        {
          step_id: "L1.c2.implement", cycle_key: "c2", loop_id: "L1",
          body_step_id: "implement", slice_kind: "loop_body", status: "pending",
        },
        {
          step_id: "L1.c2.test", cycle_key: "c2", loop_id: "L1",
          body_step_id: "test", slice_kind: "loop_body", status: "pending",
        },
        {
          step_id: "scope", cycle_key: "scope", slice_kind: "plain",
          status: "approved",
        },
      ],
    }, { id: "W1", task_id: "T1", steps: [] });

    expect(view.source).toBe("slices");
    expect(view.loops).toHaveLength(1);
    expect(view.loops[0]).toMatchObject({
      loop_id: "L1",
      concurrency: "parallel",
      status: "running",
      slice_count: 4,
      done_count: 1,
      body: ["implement", "test"],
    });
    expect(view.loops[0].cycles.map((c) => c.cycle_key)).toEqual(["c1", "c2"]);
    expect(view.loops[0].cycles[0]).toMatchObject({
      cycle_key: "c1",
      title: "认证",
      status: "running",
      slice_count: 2,
      done_count: 1,
    });
    expect(view.loops[0].cycles[0].slices.map((s) => s.step_id)).toEqual([
      "L1.c1.implement", "L1.c1.test",
    ]);
    expect(view.loops[0].cycles[0].delivers).toEqual(["登录可选单点"]);
    expect(view.loops[0].cycles[0].acceptance).toEqual(["刷新后登录态保持"]);
    // T14：读模型里的 cycle 阻塞关系原样进入视图模型。
    expect(view.loops[0].cycles[0].blocked_by).toEqual([]);
    expect(view.loops[0].cycles[1].blocked_by).toEqual(["c1"]);
    expect(view.standalone.map((s) => s.step_id)).toEqual(["scope"]);
  });
});

describe("loop kind in the slices read model", () => {
  it("exposes loop kind with its cycles and child slices", () => {
    const view = toWorkflowView({
      workflow_id: "W4",
      task_id: "T4",
      loops: [{
        loop_id: "L1",
        kind: "delivery",
        cycles: ["c1"],
        body: ["implement", "verify"],
        concurrency: "serial",
      }],
      cycles: [{
        cycle_key: "c1", title: "认证", loop_id: "L1", status: "running",
        slice_count: 2, done_count: 0, pending_decision_count: 0,
      }],
      slices: [
        {
          step_id: "L1.c1.implement", cycle_key: "c1", loop_id: "L1",
          body_step_id: "implement", slice_kind: "loop_body", status: "running",
        },
        {
          step_id: "L1.c1.verify", cycle_key: "c1", loop_id: "L1",
          body_step_id: "verify", slice_kind: "loop_body", status: "pending",
        },
      ],
    }, { id: "W4", task_id: "T4", steps: [] });

    expect(view.loops[0].kind).toBe("delivery");
    expect(view.loops[0].cycles.map((c) => c.cycle_key)).toEqual(["c1"]);
    expect(view.loops[0].cycles[0].slices.map((s) => s.step_id)).toEqual([
      "L1.c1.implement", "L1.c1.verify",
    ]);
    expect(loopKindLabel(view.loops[0].kind)).toBe("交付");
  });

  it("labels each loop kind and tolerates legacy loops without one", () => {
    expect(loopKindLabel("delivery")).toBe("交付");
    expect(loopKindLabel("verification")).toBe("验证");
    expect(loopKindLabel("integration")).toBe("集成");
    expect(loopKindLabel("refactor")).toBe("重构");
    expect(loopKindLabel(null)).toBe("");
    expect(loopKindLabel("unknown")).toBe("");

    const legacy = toWorkflowView({
      workflow_id: "W5", task_id: "T5",
      loops: [{ loop_id: "L1", concurrency: "serial" }],
      cycles: [], slices: [],
    }, { id: "W5", task_id: "T5", steps: [] });
    expect(legacy.loops[0].kind).toBeNull();
  });
});

describe("loop concurrency for the workflow page", () => {
  it("surfaces the backend's parallel/serial declaration per loop", () => {
    const view = toWorkflowView({
      workflow_id: "W2",
      task_id: "T2",
      loops: [
        { loop_id: "L1", concurrency: "parallel", cycles: ["c1", "c2"] },
        { loop_id: "L2", concurrency: "serial" },
      ],
      cycles: [],
      slices: [],
    }, { id: "W2", task_id: "T2", steps: [] });

    expect(loopConcurrencyEntries(view)).toEqual([
      { loop_id: "L1", concurrency: "parallel", label: "并行", parallel: true },
      { loop_id: "L2", concurrency: "serial", label: "串行", parallel: false },
    ]);
    expect(concurrencyLabel("parallel")).toBe("并行");
    expect(concurrencyLabel("serial")).toBe("串行");
  });

  it("reports serial loops for the steps fallback", () => {
    const view = toWorkflowView(
      { workflow_id: "W3", task_id: "T3", slices: [] },
      {
        id: "W3",
        task_id: "T3",
        steps: [
          step({ step_id: "deliver", slice_kind: "loop_header", loop_id: "deliver" }),
          step({
            step_id: "deliver.c1.implement", slice_kind: "loop_body",
            loop_id: "deliver", cycle_key: "c1", body_step_id: "implement",
          }),
          step({
            step_id: "deliver.c2.implement", slice_kind: "loop_body",
            loop_id: "deliver", cycle_key: "c2", body_step_id: "implement",
          }),
        ],
      },
    );

    expect(view.source).toBe("steps");
    expect(loopConcurrencyEntries(view)).toEqual([
      { loop_id: "deliver", concurrency: "serial", label: "串行", parallel: false },
    ]);
  });
});

describe("toWorkflowView fallback for old responses", () => {
  it("groups workflow.steps when the slices read model is empty", () => {
    const workflow = {
      id: "W9",
      task_id: "T9",
      steps: [
        step({ step_id: "deliver", slice_kind: "loop_header", loop_id: "deliver" }),
        step({
          step_id: "deliver.c1.implement", slice_kind: "loop_body",
          loop_id: "deliver", cycle_key: "c1", body_step_id: "implement",
          title: "交付循环 · c1 · 实现", status: "approved",
        }),
        step({
          step_id: "deliver.c1.test", slice_kind: "loop_body",
          loop_id: "deliver", cycle_key: "c1", body_step_id: "test",
          title: "交付循环 · c1 · 验证", status: "running",
        }),
        step({
          step_id: "deliver.c2.implement", slice_kind: "loop_body",
          loop_id: "deliver", cycle_key: "c2", body_step_id: "implement",
          title: "交付循环 · c2 · 实现",
        }),
        step({ step_id: "plain", title: "收尾" }),
      ],
    };

    const view = toWorkflowView(
      { workflow_id: "W9", task_id: "T9", slices: [] },
      workflow,
    );

    expect(view.source).toBe("steps");
    expect(view.loops.map((loop) => loop.loop_id)).toEqual(["deliver"]);
    expect(view.loops[0].concurrency).toBe("serial");
    expect(view.loops[0].cycles.map((c) => c.cycle_key)).toEqual(["c1", "c2"]);
    expect(view.loops[0].cycles[0].slices.map((s) => s.step_id)).toEqual([
      "deliver.c1.implement", "deliver.c1.test",
    ]);
    expect(view.standalone.map((s) => s.step_id)).toEqual(["plain"]);
  });
});

describe("toWorkflowView cycle_key preference (T45)", () => {
  it("prefers cycle_key over legacy slice_key, and falls back when absent", () => {
    const view = toWorkflowView(
      {
        workflow_id: "W1",
        task_id: "T1",
        loops: [],
        cycles: [],
        slices: [
          // 两个字段都在：以 cycle_key 为准。
          { step_id: "S1", cycle_key: "new", slice_key: "old", status: "pending" },
          // 只有旧字段：回退到 slice_key。
          { step_id: "S2", slice_key: "legacy", status: "pending" },
        ],
      },
      { id: "W1", task_id: "T1", steps: [] },
    );

    expect(view.standalone.map((s) => s.cycle_key)).toEqual(["new", "legacy"]);
  });
});

describe("slice refined criteria and cycle requirements", () => {
  it("maps criteria per slice and pairs them with cycle requirements", () => {
    const view = toWorkflowView({
      workflow_id: "W10",
      task_id: "T10",
      loops: [{
        loop_id: "L1", kind: "delivery", cycles: ["c1"],
        body: ["implement", "verify"], concurrency: "serial",
      }],
      cycles: [{
        cycle_key: "c1", title: "单标签筛选", loop_id: "L1", status: "running",
        slice_count: 2, done_count: 0, pending_decision_count: 0,
        entry: ["频道页可正常加载"],
        acceptance: ["选中后列表即时收窄"],
        blocked_by: [],
      }],
      slices: [
        {
          step_id: "L1.c1.implement", cycle_key: "c1", loop_id: "L1",
          body_step_id: "implement", slice_kind: "loop_body", status: "running",
          criteria: {
            present: true, entry: ["频道页可正常加载"],
            acceptance: ["选中标签后列表即时收窄"], invalid: false, warning: null,
          },
        },
        {
          step_id: "L1.c1.verify", cycle_key: "c1", loop_id: "L1",
          body_step_id: "verify", slice_kind: "loop_body", status: "pending",
          criteria: {
            present: false, entry: [], acceptance: [], invalid: false,
            warning: "尚未记录细化准则",
          },
        },
      ],
    }, { id: "W10", task_id: "T10", steps: [] });

    const cycle = view.loops[0].cycles[0];
    expect(cycle.entry).toEqual(["频道页可正常加载"]);
    expect(cycle.acceptance).toEqual(["选中后列表即时收窄"]);
    expect(cycle.slices[0].criteria).toMatchObject({
      present: true, acceptance: ["选中标签后列表即时收窄"],
    });

    const rows = sliceCriteriaRows(view);
    expect(rows.map((r) => r.slice_step_id))
      .toEqual(["L1.c1.implement", "L1.c1.verify"]);
    expect(rows[0].cycle_acceptance).toEqual(["选中后列表即时收窄"]);
    expect(rows[0].criteria?.present).toBe(true);

    expect(missingCriteriaSlices(view).map((r) => r.slice_step_id))
      .toEqual(["L1.c1.verify"]);
  });
});

describe("refactor cycle phases in the slices read model", () => {
  it("exposes expand → migrate → contract on cycles and null elsewhere", () => {
    const view = toWorkflowView({
      workflow_id: "W10",
      task_id: "T10",
      loops: [{
        loop_id: "rewrite",
        kind: "refactor",
        cycles: ["expand", "migrate", "contract"],
        body: ["implement", "verify"],
        concurrency: "serial",
      }],
      cycles: [
        {
          cycle_key: "expand", title: "盘点", loop_id: "rewrite", status: "pending",
          slice_count: 2, done_count: 0, pending_decision_count: 0,
          phase: "expand",
        },
        {
          cycle_key: "migrate", title: "迁移", loop_id: "rewrite", status: "pending",
          slice_count: 2, done_count: 0, pending_decision_count: 0,
          phase: "migrate",
        },
        {
          cycle_key: "contract", title: "收敛", loop_id: "rewrite", status: "pending",
          slice_count: 2, done_count: 0, pending_decision_count: 0,
          phase: "contract",
        },
        {
          cycle_key: "legacy", title: "旧值", loop_id: "rewrite", status: "pending",
          slice_count: 1, done_count: 0, pending_decision_count: 0,
          phase: "weird",
        },
      ],
      slices: [],
    }, { id: "W10", task_id: "T10", steps: [] });

    expect(view.loops[0].cycles.map((c) => c.phase)).toEqual([
      "expand", "migrate", "contract", null,
    ]);
  });
});
