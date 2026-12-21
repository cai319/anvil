import { describe, expect, it } from "vitest";
import {
  buildWorkflowViewModel,
  cycleAttentionDetail,
  cycleAttentionTitle,
  cycleDisplayMeta,
  displayStepMeta,
  loopConcurrencyEntries,
  loopConcurrencyTitle,
  loopDisplayMeta,
  type WorkflowSlicesModelInput,
} from "./workflowViewModel";

const FAILED_PREDECESSOR = {
  slice_id: "deliver.C4.implement",
  logical_step_id: "implement",
  reason: "lane_barrier",
  direct_slice_id: "deliver.C2.implement",
  direct_cycle_key: "C2",
  direct_logical_step_id: "implement",
  direct_status: "pending",
  failed_slice_id: "deliver.C1.implement",
  failed_cycle_key: "C1",
  failed_logical_step_id: "implement",
  failed_status: "failed",
  failed_failure_reason: "agent_exit_1",
  failed_next_retry_at: null,
  failed_retrying: false,
};

const RETRY_AT = "2026-12-18T10:00:00Z";

function backendPayload(): WorkflowSlicesModelInput {
  return {
    workflow_id: "W1",
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      kind: "delivery",
      status: "running",
      cycles: ["C1", "C2", "C3", "C4", "C5"],
      body: ["implement", "verify"],
      concurrency: "serial",
      slice_count: 10,
      done_count: 2,
      ever_done_count: 3,
      rework_in_progress_count: 1,
      rework_round: 2,
      parallel_capable: true,
      attention_cycle_keys: ["C1", "C2", "C3", "C4", "C5"],
      active_cycle_keys: ["C1", "C2", "C3", "C4", "C5"],
      attention_cycle_count: 5,
      active_cycle_count: 5,
      failed_cycle_keys: ["C1"],
      retrying_cycle_keys: ["C5"],
      lane_queued_cycle_keys: ["C4"],
      rework_cycle_keys: ["C3"],
      running_cycle_keys: ["C2"],
      ready_cycle_keys: [],
      failed_cycle_count: 1,
      retrying_cycle_count: 1,
      lane_queued_cycle_count: 1,
      rework_cycle_count: 1,
      running_cycle_count: 1,
      ready_cycle_count: 0,
      ready_slice_count: 0,
      blocked_predecessors: [FAILED_PREDECESSOR],
    }],
    cycles: [
      {
        cycle_key: "C1", title: "认证", loop_item_id: "L1", status: "failed",
        slice_count: 2, done_count: 0, ever_done_count: 0,
        rework_in_progress_count: 0, rework_round: 0, rework_in_progress: false,
        attention: true, attention_kind: "failed", attention_states: ["failed"],
        active: false, failed: true, retrying: false, lane_queued: false,
        failed_slice_count: 1, retrying_slice_count: 0, lane_queued_slice_count: 0,
        active_slice_count: 0, ready_slice_count: 0, ready: false,
        failed_slice_ids: ["deliver.C1.implement"],
        retrying_slice_ids: [], lane_queued_slice_ids: [], active_slice_ids: [],
        blocked_predecessors: [],
      },
      {
        cycle_key: "C2", title: "支付", loop_item_id: "L1", status: "running",
        slice_count: 2, done_count: 0, ever_done_count: 0,
        rework_in_progress_count: 0, rework_round: 0, rework_in_progress: false,
        attention: true, attention_kind: "active", attention_states: ["active"],
        active: true, failed: false, retrying: false, lane_queued: false,
        failed_slice_count: 0, retrying_slice_count: 0, lane_queued_slice_count: 0,
        active_slice_count: 1, ready_slice_count: 0, ready: false,
        failed_slice_ids: [], retrying_slice_ids: [], lane_queued_slice_ids: [],
        active_slice_ids: ["deliver.C2.implement"], blocked_predecessors: [],
      },
      {
        cycle_key: "C3", title: "对账", loop_item_id: "L1", status: "pending",
        slice_count: 2, done_count: 0, ever_done_count: 1,
        rework_in_progress_count: 1, rework_round: 2, rework_in_progress: true,
        attention: true, attention_kind: "rework", attention_states: ["rework"],
        active: false, failed: false, retrying: false, lane_queued: false,
        failed_slice_count: 0, retrying_slice_count: 0, lane_queued_slice_count: 0,
        active_slice_count: 0, ready_slice_count: 0, ready: false,
        failed_slice_ids: [], retrying_slice_ids: [], lane_queued_slice_ids: [],
        active_slice_ids: [], blocked_predecessors: [],
      },
      {
        cycle_key: "C4", title: "通知", loop_item_id: "L1", status: "pending",
        slice_count: 2, done_count: 0, ever_done_count: 0,
        rework_in_progress_count: 0, rework_round: 0, rework_in_progress: false,
        attention: true, attention_kind: "lane_queued",
        attention_states: ["lane_queued"],
        active: false, failed: false, retrying: false, lane_queued: true,
        failed_slice_count: 0, retrying_slice_count: 0, lane_queued_slice_count: 1,
        active_slice_count: 0, ready_slice_count: 0, ready: false,
        failed_slice_ids: [], retrying_slice_ids: [],
        lane_queued_slice_ids: ["deliver.C4.implement"],
        active_slice_ids: [], blocked_predecessors: [FAILED_PREDECESSOR],
      },
      {
        cycle_key: "C5", title: "退款", loop_item_id: "L1", status: "pending",
        slice_count: 2, done_count: 0, ever_done_count: 0,
        rework_in_progress_count: 0, rework_round: 0, rework_in_progress: false,
        attention: true, attention_kind: "retrying",
        attention_states: ["retrying"], next_retry_at: RETRY_AT,
        active: false, failed: false, retrying: true, lane_queued: false,
        failed_slice_count: 0, retrying_slice_count: 1, lane_queued_slice_count: 0,
        active_slice_count: 0, ready_slice_count: 0, ready: false,
        failed_slice_ids: [], retrying_slice_ids: ["deliver.C5.implement"],
        lane_queued_slice_ids: [], active_slice_ids: [], blocked_predecessors: [],
      },
    ],
    slices: [
      {
        step_id: "deliver.C1.implement", cycle_key: "C1", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "failed", failure_reason: "agent_exit_1", recovery_count: 5,
        failure_state: "failed", attention_kind: "failed", ever_done: true,
      },
      {
        step_id: "deliver.C1.verify", cycle_key: "C1", loop_item_id: "L1",
        logical_step_id: "verify", slice_kind: "loop_body", slice_index: 1,
        status: "pending",
      },
      {
        step_id: "deliver.C2.implement", cycle_key: "C2", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "running",
      },
      {
        step_id: "deliver.C2.verify", cycle_key: "C2", loop_item_id: "L1",
        logical_step_id: "verify", slice_kind: "loop_body", slice_index: 1,
        status: "pending",
      },
      {
        step_id: "deliver.C3.implement", cycle_key: "C3", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "pending", rework_in_progress: true, rework_round: 2,
        last_cause: "rework_reset", ever_done: true,
      },
      {
        step_id: "deliver.C3.verify", cycle_key: "C3", loop_item_id: "L1",
        logical_step_id: "verify", slice_kind: "loop_body", slice_index: 1,
        status: "pending",
      },
      {
        step_id: "deliver.C4.implement", cycle_key: "C4", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "pending", attention_kind: "lane_queued",
        blocked_reason: "lane_barrier",
        blocked: {
          state: "blocked", reason: "lane_barrier",
          object_id: "deliver.C2.implement",
          detail: "lane_predecessor=deliver.C2.implement:pending",
        },
        blocked_predecessor: FAILED_PREDECESSOR,
      },
      {
        step_id: "deliver.C4.verify", cycle_key: "C4", loop_item_id: "L1",
        logical_step_id: "verify", slice_kind: "loop_body", slice_index: 1,
        status: "pending",
      },
      {
        step_id: "deliver.C5.implement", cycle_key: "C5", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "pending", failure_reason: "agent_exit_1", recovery_count: 2,
        next_retry_at: RETRY_AT, failure_state: "retrying",
        attention_kind: "retrying", blocked_reason: "retry_backoff",
      },
      {
        step_id: "deliver.C5.verify", cycle_key: "C5", loop_item_id: "L1",
        logical_step_id: "verify", slice_kind: "loop_body", slice_index: 1,
        status: "pending",
      },
    ],
    attention_cycle_keys: ["C1", "C2", "C3", "C4", "C5"],
    attention_cycle_count: 5,
    active_cycle_count: 5,
    failed_cycle_count: 1,
    retrying_cycle_count: 1,
    lane_queued_cycle_count: 1,
    rework_cycle_count: 1,
    running_cycle_count: 1,
    ready_cycle_count: 0,
    parallel_capable: true,
  };
}

describe("multi-active / failed / Lane-queued Cycle attention (#497)", () => {
  it("maps attention fields, keeps every cycle and derives concurrency from facts", () => {
    const view = buildWorkflowViewModel(backendPayload(), null);
    const loop = view.loops[0];

    expect(loop.concurrency).toBe("parallel");
    expect(loop.concurrency_label).toBe("并行");
    expect(loop.parallel).toBe(true);
    expect(loop.parallel_capable).toBe(true);
    expect(loopConcurrencyEntries(view)[0]).toMatchObject({
      loop_item_id: "L1", concurrency: "parallel", label: "并行", parallel: true,
    });
    expect(loopConcurrencyTitle(loop)).not.toContain("后端声明");

    expect(loop.cycles.map((cycle) => cycle.cycle_key)).toEqual([
      "C1", "C2", "C3", "C4", "C5",
    ]);
    expect(loop.attention_cycles.map((cycle) => cycle.cycle_key)).toEqual([
      "C1", "C5", "C4", "C3", "C2",
    ]);
    expect(loop.attention_cycle_count).toBe(5);
    expect(loop.active_cycle_count).toBe(5);
    expect(loop.failed_cycle_count).toBe(1);
    expect(loop.retrying_cycle_count).toBe(1);
    expect(loop.lane_queued_cycle_count).toBe(1);
    expect(loop.rework_cycle_count).toBe(1);
    expect(loop.running_cycle_count).toBe(1);
    expect(loop.attention_cycle_keys).toEqual([
      "C1", "C5", "C4", "C3", "C2",
    ]);
    expect(loop.active_cycle_keys).toEqual(loop.attention_cycle_keys);
    expect(loop.blocked_predecessors).toHaveLength(1);
    expect(loop.blocked_predecessors[0]).toMatchObject({
      failed_slice_id: "deliver.C1.implement",
      failed_cycle_key: "C1",
      direct_slice_id: "deliver.C2.implement",
    });
    // Default focus is the most urgent attention Cycle (failed), not generic pending.
    expect(loop.current_cycle?.cycle_key).toBe("C1");

    const cycles = Object.fromEntries(loop.cycles.map((c) => [c.cycle_key, c]));
    expect(cycles.C1).toMatchObject({
      attention: true, attention_kind: "failed", failed: true,
      failed_slice_count: 1, failed_slice_ids: ["deliver.C1.implement"],
    });
    expect(cycles.C2).toMatchObject({
      attention: true, attention_kind: "active", active: true,
    });
    expect(cycles.C3).toMatchObject({
      attention: true, attention_kind: "rework", rework_in_progress: true,
      rework_round: 2,
    });
    expect(cycles.C4).toMatchObject({
      attention: true, attention_kind: "lane_queued", lane_queued: true,
      lane_queued_slice_count: 1,
    });
    expect(cycles.C5).toMatchObject({
      attention: true, attention_kind: "retrying", retrying: true,
      next_retry_at: RETRY_AT, retrying_slice_count: 1,
    });

    expect(view.attention_cycle_count).toBe(5);
    expect(view.failed_cycle_count).toBe(1);
    expect(view.retrying_cycle_count).toBe(1);
    expect(view.lane_queued_cycle_count).toBe(1);
    expect(view.rework_cycle_count).toBe(1);
    expect(view.running_cycle_count).toBe(1);
    expect(view.parallel_capable).toBe(true);
    expect(view.attention_cycles.map((c) => c.cycle_key)).toEqual([
      "C1", "C5", "C4", "C3", "C2",
    ]);

    const slices = Object.fromEntries(view.slices.map((s) => [s.step_id, s]));
    expect(slices["deliver.C1.implement"]).toMatchObject({
      failure_reason: "agent_exit_1",
      recovery_count: 5,
      failure_state: "failed",
      attention_kind: "failed",
    });
    expect(slices["deliver.C4.implement"]).toMatchObject({
      attention_kind: "lane_queued",
      failure_state: null,
    });
    expect(slices["deliver.C4.implement"].blocked_predecessor).toMatchObject({
      direct_cycle_key: "C2",
      failed_cycle_key: "C1",
      failed_slice_id: "deliver.C1.implement",
      reason: "lane_barrier",
    });
    expect(slices["deliver.C5.implement"]).toMatchObject({
      failure_state: "retrying",
      attention_kind: "retrying",
      next_retry_at: RETRY_AT,
      recovery_count: 2,
    });
  });

  it("derives attention/retry/concurrency labels into display metadata", () => {
    const view = buildWorkflowViewModel(backendPayload(), null);
    const loop = view.loops[0];
    const cycles = Object.fromEntries(loop.cycles.map((c) => [c.cycle_key, c]));
    const slices = Object.fromEntries(view.slices.map((s) => [s.step_id, s]));

    expect(displayStepMeta(slices["deliver.C1.implement"]).label)
      .toBe("失败 · 待恢复");
    expect(displayStepMeta(slices["deliver.C5.implement"]).label)
      .toBe(`待重试（退避至 ${RETRY_AT}）`);
    expect(displayStepMeta(slices["deliver.C4.implement"]).label)
      .toBe("Lane 排队（前驱失败）");
    expect(displayStepMeta(slices["deliver.C3.implement"]).label)
      .toBe("返工中 · 第 2 轮");
    expect(displayStepMeta(slices["deliver.C2.verify"]).label).toBe("待办");

    expect(cycleDisplayMeta(cycles.C1).label).toBe("失败 · 待恢复");
    expect(cycleDisplayMeta(cycles.C5).label).toBe(`待重试（退避至 ${RETRY_AT}）`);
    expect(cycleDisplayMeta(cycles.C4).label).toBe("Lane 排队（前驱失败）");
    expect(cycleDisplayMeta(cycles.C3).label).toBe("返工中 · 第 2 轮");
    expect(cycleDisplayMeta(cycles.C2).label).toBe("进行中");
    expect(loopDisplayMeta(loop).label).toBe("失败 · 待恢复");

    const laneDetail = cycleAttentionDetail(cycles.C4);
    expect(laneDetail).toContain("Lane 排队（前驱失败）");
    expect(laneDetail).toContain("C2 / deliver.C2.implement");
    expect(laneDetail).toContain("C1 / deliver.C1.implement");
    expect(cycleAttentionTitle(cycles.C1)).toContain("失败 · 待恢复");
    expect(cycleAttentionTitle(cycles.C5)).toContain(RETRY_AT);
  });

  it("shows ready pending slices as executable and keeps legacy defaults safe", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W-LEGACY",
      task_id: "T-LEGACY",
      loops: [{
        loop_item_id: "L1", concurrency: "serial",
        cycles: ["c1", "c2"], body: ["implement"],
      }],
      cycles: [
        { cycle_key: "c1", loop_item_id: "L1" },
        { cycle_key: "c2", loop_item_id: "L1" },
      ],
      slices: [
        {
          step_id: "L1.c1.implement", cycle_key: "c1", loop_item_id: "L1",
          logical_step_id: "implement", slice_kind: "loop_body",
          status: "running",
        },
        {
          step_id: "L1.c2.implement", cycle_key: "c2", loop_item_id: "L1",
          logical_step_id: "implement", slice_kind: "loop_body",
          status: "pending", ready: true,
        },
      ],
    }, null);
    const loop = view.loops[0];
    expect(loop.concurrency).toBe("parallel");
    expect(loop.parallel_capable).toBe(true);
    const readySlice = view.slices.find((s) => s.step_id === "L1.c2.implement")!;
    expect(displayStepMeta(readySlice).label).toBe("可执行");
    const readyCycle = loop.cycles.find((cycle) => cycle.cycle_key === "c2")!;
    expect(readyCycle.ready).toBe(true);
    expect(cycleDisplayMeta(readyCycle).label).toBe("可执行");
    expect(loop.ready_cycle_keys).toEqual(["c2"]);
    expect(readySlice.blocked_predecessor).toBeNull();
    expect(readySlice.failure_state).toBeNull();
    expect(loop.attention_cycles.map((c) => c.cycle_key)).toEqual(["c1"]);
    expect(loop.blocked_predecessors).toEqual([]);
  });

  it("keeps multiple active and multiple rework cycles in the attention list", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W-MULTI",
      task_id: "T-MULTI",
      loops: [{
        loop_item_id: "L1", kind: "delivery", concurrency: "parallel",
        cycles: ["A1", "A2", "R1", "R2"], body: ["implement"],
      }],
      cycles: [
        { cycle_key: "A1", title: "活跃一", loop_item_id: "L1", status: "running" },
        { cycle_key: "A2", title: "活跃二", loop_item_id: "L1", status: "submitted" },
        {
          cycle_key: "R1", title: "返工一", loop_item_id: "L1", status: "pending",
          rework_in_progress: true, rework_round: 1, rework_in_progress_count: 1,
        },
        {
          cycle_key: "R2", title: "返工二", loop_item_id: "L1", status: "pending",
          rework_in_progress: true, rework_round: 2, rework_in_progress_count: 1,
        },
      ],
      slices: [
        { step_id: "L1.A1.implement", cycle_key: "A1", loop_item_id: "L1",
          logical_step_id: "implement", slice_kind: "loop_body", status: "running" },
        { step_id: "L1.A2.implement", cycle_key: "A2", loop_item_id: "L1",
          logical_step_id: "implement", slice_kind: "loop_body", status: "submitted" },
        { step_id: "L1.R1.implement", cycle_key: "R1", loop_item_id: "L1",
          logical_step_id: "implement", slice_kind: "loop_body", status: "pending",
          rework_in_progress: true, rework_round: 1, last_cause: "rework_reset" },
        { step_id: "L1.R2.implement", cycle_key: "R2", loop_item_id: "L1",
          logical_step_id: "implement", slice_kind: "loop_body", status: "pending",
          rework_in_progress: true, rework_round: 2, last_cause: "rework_target" },
      ],
    }, null);
    const loop = view.loops[0];
    expect(loop.attention_cycle_keys).toEqual(["R1", "R2", "A1", "A2"]);
    expect(loop.running_cycle_count).toBe(2);
    expect(loop.rework_cycle_count).toBe(2);
    expect(loop.attention_cycle_count).toBe(4);
    expect(view.attention_cycle_count).toBe(4);
    expect(view.running_cycle_count).toBe(2);
    expect(view.rework_cycle_count).toBe(2);
  });
});
