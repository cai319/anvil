import { describe, expect, it } from "vitest";
import { buildWorkflowViewModel } from "./workflowViewModel";
import { step } from "./testUtils";

describe("buildWorkflowViewModel with a slices read model", () => {
  it("builds loops, cycles, phases, status, pending decisions and concurrency from slices", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      loops: [{
        loop_item_id: "rewrite",
        kind: "refactor",
        parent_loop_item_id: null,
        depth: 0,
        status: "",
        cycles: ["expand", "migrate"],
        body: ["implement", "verify"],
        concurrency: "parallel",
        slice_count: 3,
        done_count: 1,
        pending_decision_count: 1,
      }],
      cycles: [
        {
          cycle_key: "expand",
          title: "盘点",
          loop_item_id: "rewrite",
          status: "",
          slice_count: 2,
          done_count: 1,
          pending_decision_count: 0,
          phase: "expand",
          delivers: ["迁移清单"],
          acceptance: ["覆盖全部调用点"],
          entry: ["基线测试通过"],
          blocked_by: [],
        },
        {
          cycle_key: "migrate",
          title: "迁移",
          loop_item_id: "rewrite",
          status: "",
          slice_count: 1,
          done_count: 0,
          pending_decision_count: 1,
          phase: "weird",
          blocked_by: ["expand"],
        },
      ],
      slices: [
        {
          step_id: "rewrite.expand.implement",
          cycle_key: "expand",
          loop_item_id: "rewrite",
          logical_step_id: "implement",
          slice_kind: "loop_body",
          slice_index: 0,
          status: "approved",
          role_slug: "developer",
          title: "盘点实现",
        },
        {
          step_id: "rewrite.expand.verify",
          cycle_key: "expand",
          loop_item_id: "rewrite",
          logical_step_id: "verify",
          slice_kind: "loop_body",
          slice_index: 1,
          status: "running",
          role_slug: "qa",
          title: "盘点验证",
        },
        {
          step_id: "rewrite.migrate.implement",
          cycle_key: "migrate",
          loop_item_id: "rewrite",
          logical_step_id: "implement",
          slice_kind: "loop_body",
          slice_index: 0,
          status: "pending",
          pending_decision_id: "dec-1",
          role_slug: "developer",
          title: "迁移实现",
        },
      ],
    }, { id: "W1", task_id: "T1", steps: [] });

    expect(view.source).toBe("slices");
    expect(view.workflow_id).toBe("W1");
    expect(view.task_id).toBe("T1");
    expect(view.status).toBe("running");
    expect(view.status_meta).toEqual({ label: "进行中", tone: "orange" });

    expect(view.loops).toHaveLength(1);
    const loop = view.loops[0];
    expect(loop).toMatchObject({
      loop_id: "rewrite",
      kind: "refactor",
      kind_label: "重构",
      parent_loop_id: null,
      depth: 0,
      status: "running",
      concurrency: "parallel",
      concurrency_label: "并行",
      parallel: true,
      slice_count: 3,
      done_count: 1,
      pending_decision_count: 1,
    });
    expect(loop.cycles.map((cycle) => cycle.cycle_key)).toEqual(["expand", "migrate"]);
    expect(loop.cycles.map((cycle) => cycle.phase)).toEqual(["expand", null]);

    const [expand, migrate] = loop.cycles;
    expect(expand).toMatchObject({
      title: "盘点",
      loop_id: "rewrite",
      status: "running",
      slice_count: 2,
      done_count: 1,
      pending_decision_count: 0,
      delivers: ["迁移清单"],
      acceptance: ["覆盖全部调用点"],
      entry: ["基线测试通过"],
      blocked_by: [],
    });
    expect(expand.slices.map((slice) => slice.step_id)).toEqual([
      "rewrite.expand.implement",
      "rewrite.expand.verify",
    ]);
    expect(expand.slices[0]).toMatchObject({
      title: "盘点实现",
      role_slug: "developer",
      loop_id: "rewrite",
      body_step_id: "implement",
      slice_kind: "loop_body",
      status: "approved",
    });

    expect(migrate).toMatchObject({
      status: "pending",
      blocked_by: ["expand"],
      pending_decision_count: 1,
      phase: null,
    });
    expect(migrate.slices[0].pending_decision_id).toBe("dec-1");

    expect(view.cycles.map((cycle) => cycle.cycle_key)).toEqual(["expand", "migrate"]);
    expect(view.pending_decision_count).toBe(1);
  });

  it("carries waiting facts from the slices read model through slices, cycles, loops and the workflow", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W2",
      task_id: "T2",
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
      loops: [{
        loop_item_id: "L1",
        cycles: ["c1", "c2"],
        concurrency: "serial",
      }],
      cycles: [
        { cycle_key: "c1", loop_item_id: "L1", slice_count: 1 },
        { cycle_key: "c2", loop_item_id: "L1", slice_count: 1 },
      ],
      slices: [
        {
          step_id: "L1.c1.implement",
          cycle_key: "c1",
          loop_item_id: "L1",
          status: "running",
          waiting_for_human: true,
          waiting_reason: "decision_pending",
          waiting_since: "2026-12-15T01:00:00Z",
        },
        {
          step_id: "L1.c2.implement",
          cycle_key: "c2",
          loop_item_id: "L1",
          status: "pending",
        },
      ],
    }, { id: "W2", task_id: "T2", steps: [] });

    expect(view).toMatchObject({
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
    });
    expect(view.loops[0]).toMatchObject({
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
      concurrency: "serial",
      concurrency_label: "串行",
      parallel: false,
    });
    const [waitingCycle, idleCycle] = view.loops[0].cycles;
    expect(waitingCycle).toMatchObject({
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
    });
    expect(idleCycle).toMatchObject({
      waiting_for_human: false,
      waiting_reason: null,
      waiting_since: null,
    });
    expect(waitingCycle.slices[0]).toMatchObject({
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
    });
  });

  it("keeps nested loop parent/depth and attaches cycles to their loop", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W4",
      task_id: "T4",
      loops: [
        {
          loop_item_id: "deliver",
          kind: "delivery",
          depth: 0,
          cycles: ["c1"],
          concurrency: "parallel",
        },
        {
          loop_item_id: "nested",
          kind: "verification",
          parent_loop_item_id: "deliver",
          depth: 1,
          cycles: ["v1"],
          concurrency: "serial",
        },
      ],
      cycles: [
        { cycle_key: "c1", loop_item_id: "deliver", slice_count: 1 },
        { cycle_key: "v1", loop_item_id: "nested", slice_count: 1 },
      ],
      slices: [
        {
          step_id: "deliver.c1.implement",
          cycle_key: "c1",
          loop_item_id: "deliver",
          status: "approved",
        },
        {
          step_id: "nested.v1.verify",
          cycle_key: "v1",
          loop_item_id: "nested",
          status: "running",
        },
      ],
    }, { id: "W4", task_id: "T4", steps: [] });

    const [outer, inner] = view.loops;
    expect(outer).toMatchObject({
      loop_id: "deliver",
      parent_loop_id: null,
      depth: 0,
      concurrency: "parallel",
      parallel: true,
      concurrency_label: "并行",
    });
    expect(outer.cycles.map((cycle) => cycle.cycle_key)).toEqual(["c1"]);
    expect(inner).toMatchObject({
      loop_id: "nested",
      kind: "verification",
      kind_label: "验证",
      parent_loop_id: "deliver",
      depth: 1,
      concurrency: "serial",
      parallel: false,
      concurrency_label: "串行",
      status: "running",
    });
    expect(inner.cycles.map((cycle) => cycle.cycle_key)).toEqual(["v1"]);
    expect(inner.slices.map((slice) => slice.step_id)).toEqual(["nested.v1.verify"]);
  });

  it("aggregates statuses with a single priority order and stable display meta", () => {
    const base = {
      workflow_id: "W3",
      task_id: "T3",
      loops: [{ loop_item_id: "L1", cycles: ["c1"] }],
      cycles: [{ cycle_key: "c1", loop_item_id: "L1" }],
    };
    const failed = buildWorkflowViewModel({
      ...base,
      slices: [
        { step_id: "L1.c1.a", cycle_key: "c1", loop_item_id: "L1", status: "approved" },
        { step_id: "L1.c1.b", cycle_key: "c1", loop_item_id: "L1", status: "running" },
        { step_id: "L1.c1.c", cycle_key: "c1", loop_item_id: "L1", status: "failed" },
      ],
    }, null);
    expect(failed.status).toBe("failed");
    expect(failed.status_meta).toEqual({ label: "失败", tone: "red" });
    expect(failed.loops[0].status).toBe("failed");
    expect(failed.loops[0].status_meta.tone).toBe("red");
    expect(failed.cycles[0].status).toBe("failed");

    const rejected = buildWorkflowViewModel({
      ...base,
      slices: [
        { step_id: "L1.c1.a", cycle_key: "c1", loop_item_id: "L1", status: "rejected" },
        { step_id: "L1.c1.b", cycle_key: "c1", loop_item_id: "L1", status: "running" },
      ],
    }, null);
    expect(rejected.status).toBe("rejected");
    expect(rejected.status_meta).toEqual({ label: "已驳回", tone: "red" });

    const done = buildWorkflowViewModel({
      ...base,
      slices: [
        { step_id: "L1.c1.a", cycle_key: "c1", loop_item_id: "L1", status: "approved" },
        { step_id: "L1.c1.b", cycle_key: "c1", loop_item_id: "L1", status: "skipped" },
      ],
    }, null);
    expect(done.status).toBe("approved");
    expect(done.status_meta).toEqual({ label: "完成", tone: "green" });
    expect(done.done_count).toBe(2);
    expect(done.total_count).toBe(2);
  });
});

describe("buildWorkflowViewModel fallback to legacy workflow.steps", () => {
  it("builds equivalent loops/cycles and carries legacy wait fields when slices are empty", () => {
    const workflow = {
      id: "W9",
      task_id: "T9",
      aggregate_status: "running",
      steps: [
        step({ step_id: "deliver", slice_kind: "loop_header", loop_id: "deliver" }),
        step({
          step_id: "deliver.c1.implement",
          slice_kind: "loop_body",
          loop_id: "deliver",
          cycle_key: "c1",
          body_step_id: "implement",
          title: "交付循环 · c1 · 实现",
          status: "approved",
        }),
        step({
          step_id: "deliver.c1.test",
          slice_kind: "loop_body",
          loop_id: "deliver",
          cycle_key: "c1",
          body_step_id: "test",
          title: "交付循环 · c1 · 验证",
          status: "running",
          waiting_for_human: true,
          waiting_reason: "legacy_mention",
          waiting_since: "2026-12-15T02:00:00Z",
        }),
        step({
          step_id: "deliver.c2.implement",
          slice_kind: "loop_body",
          loop_id: "deliver",
          cycle_key: "c2",
          body_step_id: "implement",
          title: "交付循环 · c2 · 实现",
        }),
        step({ step_id: "plain", title: "收尾" }),
      ],
    };

    const view = buildWorkflowViewModel({ slices: [] }, workflow);

    expect(view.source).toBe("steps");
    expect(view.workflow_id).toBe("W9");
    expect(view.task_id).toBe("T9");
    expect(view.status).toBe("running");
    expect(view.loops.map((loop) => loop.loop_id)).toEqual(["deliver"]);
    expect(view.loops[0]).toMatchObject({
      kind: null,
      kind_label: "",
      parent_loop_id: null,
      depth: 0,
      concurrency: "serial",
      concurrency_label: "串行",
      parallel: false,
      slice_count: 3,
      done_count: 1,
      waiting_for_human: true,
      waiting_reason: "legacy_mention",
      waiting_since: "2026-12-15T02:00:00Z",
    });
    expect(view.loops[0].cycles.map((cycle) => cycle.cycle_key)).toEqual(["c1", "c2"]);
    expect(view.loops[0].cycles[0].slices.map((slice) => slice.step_id)).toEqual([
      "deliver.c1.implement",
      "deliver.c1.test",
    ]);
    expect(view.loops[0].cycles[0]).toMatchObject({
      status: "running",
      phase: null,
      waiting_for_human: true,
      waiting_reason: "legacy_mention",
    });
    expect(view.loops[0].cycles[1]).toMatchObject({
      status: "pending",
      waiting_for_human: false,
    });
    expect(view.standalone.map((slice) => slice.step_id)).toEqual(["plain"]);
    expect(view.cycles.map((cycle) => cycle.cycle_key)).toEqual(["c1", "c2"]);
    expect(view.waiting_for_human).toBe(true);
    expect(view.waiting_reason).toBe("legacy_mention");
  });

  it("falls back to steps when slices response is missing or unscoped", () => {
    const workflow = {
      id: "W10",
      task_id: "T10",
      steps: [
        step({ step_id: "S1", title: "第一步" }),
        step({ step_id: "S2", title: "第二步", status: "approved" }),
      ],
    };
    const fromNull = buildWorkflowViewModel(null, workflow);
    const fromEmpty = buildWorkflowViewModel({}, workflow);
    expect(fromNull.source).toBe("steps");
    expect(fromEmpty.source).toBe("steps");
    expect(fromNull).toEqual(fromEmpty);
    expect(fromNull.standalone.map((slice) => slice.step_id)).toEqual(["S1", "S2"]);
    expect(fromNull.status).toBe("pending");
    expect(fromNull.done_count).toBe(1);
    expect(fromNull.total_count).toBe(2);
  });
});

describe("buildWorkflowViewModel missing fields and determinism", () => {
  it("defaults missing fields without crashing", () => {
    const empty = buildWorkflowViewModel({}, { id: "W0" });
    expect(empty).toMatchObject({
      workflow_id: "W0",
      task_id: "",
      source: "steps",
      status: "pending",
      status_meta: { label: "待办", tone: "gray" },
      done_count: 0,
      total_count: 0,
      pending_decision_count: 0,
      waiting_for_human: false,
      waiting_reason: null,
      waiting_since: null,
      loops: [],
      cycles: [],
      standalone: [],
    });

    const nothing = buildWorkflowViewModel(null, null);
    expect(nothing).toMatchObject({
      workflow_id: "",
      task_id: "",
      source: "steps",
      status: "pending",
      loops: [],
      cycles: [],
      standalone: [],
    });

    const partial = buildWorkflowViewModel({
      loops: [{}],
      cycles: [{}],
      slices: [{ step_id: "S1" }],
    }, { id: "W1" });
    expect(partial.source).toBe("slices");
    expect(partial.loops[0]).toMatchObject({
      loop_id: "",
      kind: null,
      kind_label: "",
      parent_loop_id: null,
      depth: 0,
      status: "pending",
      status_meta: { label: "待办", tone: "gray" },
      body: [],
      concurrency: "serial",
      slice_count: 0,
      done_count: 0,
      pending_decision_count: 0,
      cycles: [],
      slices: [],
      waiting_for_human: false,
    });
    expect(partial.standalone[0]).toMatchObject({
      step_id: "S1",
      title: null,
      role_slug: null,
      cycle_key: "S1",
      loop_id: null,
      body_step_id: null,
      slice_kind: "plain",
      slice_index: 0,
      status: "pending",
      status_meta: { label: "待办", tone: "gray" },
      pending_decision_id: null,
      criteria: null,
      waiting_for_human: false,
      waiting_reason: null,
      waiting_since: null,
    });
  });

  it("is deterministic and does not mutate its inputs", () => {
    const slices = {
      workflow_id: "W20",
      task_id: "T20",
      loops: [{
        loop_item_id: "L1",
        kind: "delivery",
        cycles: ["c1"],
        concurrency: "parallel",
        waiting_for_human: true,
        waiting_reason: "gate",
        waiting_since: "2026-12-15T03:00:00Z",
      }],
      cycles: [{
        cycle_key: "c1",
        loop_item_id: "L1",
        phase: "expand",
        title: "认证",
        blocked_by: [],
      }],
      slices: [{
        step_id: "L1.c1.implement",
        cycle_key: "c1",
        loop_item_id: "L1",
        logical_step_id: "implement",
        status: "running",
        pending_decision_id: "dec-9",
        waiting_for_human: true,
        waiting_reason: "gate",
        waiting_since: "2026-12-15T03:00:00Z",
      }],
    };
    const workflow = { id: "W20", task_id: "T20", steps: [] };
    const beforeSlices = structuredClone(slices);
    const beforeWorkflow = structuredClone(workflow);

    const first = buildWorkflowViewModel(slices, workflow);
    const second = buildWorkflowViewModel(slices, workflow);

    expect(first).toEqual(second);
    expect(slices).toEqual(beforeSlices);
    expect(workflow).toEqual(beforeWorkflow);
    expect(first.loops[0].cycles[0].phase).toBe("expand");
    expect(first.pending_decision_count).toBe(1);
  });
});
