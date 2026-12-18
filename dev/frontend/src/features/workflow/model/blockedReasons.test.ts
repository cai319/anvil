import { describe, expect, it } from "vitest";
import {
  BLOCKED_REASONS,
  type BlockedReason,
} from "../../../shared/domain/vocabulary";
import { blockedReasonLabel } from "../../../shared/domain/labels";
import {
  blockedReasonPresentation,
  buildWorkflowViewModel,
  cycleBlockedSummary,
  cycleDisplayMeta,
  displayStepMeta,
  loopBlockedSummary,
  loopDisplayMeta,
  stepStatusTitle,
  type WorkflowSlicesModelInput,
} from "./workflowViewModel";

const RETRY_AT = "2026-12-18T10:00:00Z";

const PREDECESSOR = {
  slice_id: "deliver.C2.verify",
  logical_step_id: "verify",
  reason: "lane_barrier",
  direct_slice_id: "deliver.C2.verify",
  direct_cycle_key: "C2",
  direct_logical_step_id: "verify",
  direct_status: "failed",
  failed_slice_id: "deliver.C2.verify",
  failed_cycle_key: "C2",
  failed_logical_step_id: "verify",
  failed_status: "failed",
  failed_failure_reason: "agent_exit_1",
  failed_next_retry_at: null,
  failed_retrying: false,
};

function blockedSlice(
  reason: BlockedReason,
  overrides: Record<string, unknown> = {},
) {
  return {
    step_id: `L1.c1.${reason}`,
    cycle_key: "c1",
    loop_item_id: "L1",
    logical_step_id: reason,
    slice_kind: "loop_body",
    status: "pending",
    ready: false,
    blocked_reason: reason,
    blocked: {
      state: "blocked",
      reason,
      object_id: `obj-${reason}`,
      detail: `${reason}=detail`,
    },
    ...overrides,
  };
}

function payloadFor(slices: Record<string, unknown>[]): WorkflowSlicesModelInput {
  return {
    workflow_id: "W1",
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      cycles: ["c1"],
      body: ["audit-code"],
      concurrency: "serial",
      slice_count: slices.length,
    }],
    cycles: [{
      cycle_key: "c1",
      title: "认证",
      loop_item_id: "L1",
      slice_count: slices.length,
    }],
    slices: slices as never,
    total_count: slices.length,
  };
}

describe("Blocked(reason) presentation (#499)", () => {
  it("maps every blocked reason to its shared Chinese label and object/detail tooltip", () => {
    const slices = BLOCKED_REASONS.map((reason) => blockedSlice(reason, {
      blocked: {
        state: "blocked",
        reason,
        object_id: `obj-${reason}`,
        detail: `${reason}=detail`,
      },
      blocked_predecessor: reason === "lane_barrier" ? PREDECESSOR : undefined,
      next_retry_at: reason === "retry_backoff" ? RETRY_AT : undefined,
      failure_reason: reason === "retry_backoff" ? "agent_exit_1" : undefined,
      recovery_count: reason === "retry_backoff" ? 2 : 0,
      failure_state: reason === "retry_backoff" ? "retrying" : undefined,
      attention_kind: reason === "lane_barrier" ? "lane_queued" : undefined,
    }));
    const view = buildWorkflowViewModel(payloadFor(slices), null);

    for (const reason of BLOCKED_REASONS) {
      const slice = view.slices.find((item) => item.step_id === `L1.c1.${reason}`)!;
      expect(slice.blocked_reason).toBe(reason);
      const meta = displayStepMeta(slice);
      if (reason === "lane_barrier") {
        expect(meta.label).toBe("Lane 排队（前驱失败）");
      } else if (reason === "retry_backoff") {
        expect(meta.label).toBe(`待重试（退避至 ${RETRY_AT}）`);
      } else {
        expect(meta.label).toBe(blockedReasonLabel(reason));
      }
      expect(meta.label).not.toBe("待办");

      const title = stepStatusTitle(slice);
      expect(title).toBeTruthy();
      expect(title).toContain(meta.label);
      expect(title).toContain(`obj-${reason}`);
      if (reason === "lane_barrier") {
        expect(title).toContain("C2 / deliver.C2.verify");
      } else {
        expect(title).toContain(`${reason}=detail`);
      }
      if (reason === "retry_backoff") {
        expect(title).toContain(RETRY_AT);
      }
    }
  });

  it("marks ready pending slices as executable and degrades safely for legacy rows", () => {
    const view = buildWorkflowViewModel(payloadFor([
      {
        step_id: "sl_ready", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "audit-code", slice_kind: "loop_body",
        status: "pending", ready: true,
      },
      {
        step_id: "sl_legacy", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "audit-code", slice_kind: "loop_body",
        status: "pending", blocked_reason: "unknown_legacy_reason",
      },
      {
        step_id: "sl_plain", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "audit-code", slice_kind: "loop_body",
        status: "pending",
      },
    ]), null);

    const byId = Object.fromEntries(view.slices.map((s) => [s.step_id, s]));
    expect(displayStepMeta(byId.sl_ready).label).toBe("可执行");
    expect(displayStepMeta(byId.sl_legacy).label).toBe("unknown_legacy_reason");
    expect(stepStatusTitle(byId.sl_legacy)).toContain("unknown_legacy_reason");
    expect(displayStepMeta(byId.sl_plain).label).toBe("待办");
    expect(stepStatusTitle(byId.sl_plain)).toBeUndefined();
  });

  it("builds blocked summaries for cycles and loops with centralized labels/tooltips", () => {
    const view = buildWorkflowViewModel(payloadFor([
      blockedSlice("role_busy", {
        blocked: {
          state: "blocked", reason: "role_busy",
          object_id: "developer", detail: "role_busy=developer",
        },
      }),
      blockedSlice("cycle_gate", {
        step_id: "L1.c1.gate",
        blocked: {
          state: "blocked", reason: "cycle_gate",
          object_id: "cyc_gate_1", detail: "cycle_blocked_by=cyc_gate_1",
        },
      }),
    ]), null);
    const loop = view.loops[0];
    const cycle = loop.cycles[0];

    expect(cycleDisplayMeta(cycle).label).toBe("角色忙碌");
    expect(loopDisplayMeta(loop).label).toBe("角色忙碌");

    const cycleSummary = cycleBlockedSummary(cycle);
    expect(cycleSummary).not.toBeNull();
    expect(cycleSummary!.label).toContain("角色忙碌");
    expect(cycleSummary!.label).toContain("迭代门禁未满足");
    expect(cycleSummary!.tooltip).toContain("developer");
    expect(cycleSummary!.tooltip).toContain("role_busy=developer");
    expect(cycleSummary!.tooltip).toContain("cyc_gate_1");
    expect(cycleSummary!.count).toBe(2);

    const loopSummary = loopBlockedSummary(loop);
    expect(loopSummary).not.toBeNull();
    expect(loopSummary!.label).toContain("角色忙碌");
    expect(loopSummary!.tooltip).toContain("cycle_blocked_by=cyc_gate_1");
  });

  it("prefers the actual blocked reason over rework when summarizing blocked rework slices", () => {
    const view = buildWorkflowViewModel(payloadFor([
      blockedSlice("role_busy", {
        rework_in_progress: true,
        rework_round: 2,
        last_cause: "rework_reset",
        blocked: {
          state: "blocked", reason: "role_busy",
          object_id: "developer", detail: "role_busy=developer",
        },
      }),
      blockedSlice("lane_barrier", {
        step_id: "L1.c1.lane",
        rework_in_progress: true,
        rework_round: 1,
        last_cause: "rework_reset",
        attention_kind: "lane_queued",
        blocked_predecessor: PREDECESSOR,
        blocked: {
          state: "blocked", reason: "lane_barrier",
          object_id: "C0", detail: "lane_barrier=C0",
        },
      }),
    ]), null);
    const cycle = view.loops[0].cycles[0];
    const summary = cycleBlockedSummary(cycle);

    expect(summary).not.toBeNull();
    expect(summary!.labels).toEqual([
      "角色忙碌", "Lane 排队（前驱失败）",
    ]);
    expect(summary!.label).not.toContain("返工中");
    expect(summary!.tooltip).toContain("role_busy=developer");
    expect(summary!.tooltip).toContain("C2 / deliver.C2.verify");
  });

  it("exposes one shared presentation helper for all consumers", () => {
    const presentation = blockedReasonPresentation("role_busy", {
      objectId: "developer",
      detail: "role_busy=developer",
    });
    expect(presentation).toMatchObject({
      reason: "role_busy",
      label: "角色忙碌",
      objectId: "developer",
      objectLabel: "角色",
      detail: "role_busy=developer",
    });
    expect(presentation!.tooltip).toContain("角色忙碌");
    expect(presentation!.tooltip).toContain("角色：developer");
    expect(presentation!.tooltip).toContain("role_busy=developer");
    expect(blockedReasonPresentation("", null)).toBeNull();
  });
});

describe("custom Logical Step phase labels (#499)", () => {
  it("prefers logical_step_id for canonical hashed Slices", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W-CANON",
      task_id: "T-CANON",
      loops: [{
        loop_item_id: "L1",
        cycles: ["c1"],
        body: ["audit-code", "audit-security", "verify", "decide"],
        concurrency: "serial",
      }],
      cycles: [{
        cycle_key: "c1",
        title: "审计",
        loop_item_id: "L1",
        status: "running",
      }],
      slices: [
        {
          step_id: "sl_9f8e7d6c5b4a3210",
          slice_id: "sl_9f8e7d6c5b4a3210",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "audit-code",
          slice_kind: "loop_body",
          slice_index: 0,
          status: "running",
        },
        {
          step_id: "sl_1a2b3c4d5e6f7890",
          slice_id: "sl_1a2b3c4d5e6f7890",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "audit-security",
          slice_kind: "loop_body",
          slice_index: 1,
          status: "pending",
        },
        {
          step_id: "sl_abcdef1234567890",
          slice_id: "sl_abcdef1234567890",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "verify",
          slice_kind: "loop_body",
          slice_index: 2,
          status: "pending",
        },
        {
          step_id: "sl_0987654321fedcba",
          slice_id: "sl_0987654321fedcba",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "decide",
          slice_kind: "loop_body",
          slice_index: 3,
          status: "pending",
        },
      ],
    }, null);

    const cycle = view.loops[0].cycles[0];
    expect(cycle.phase_label).toBe("audit-code");
    expect(view.loops[0].current_phase).toBe("audit-code");
    expect(cycle.phases.map((phase) => phase.label)).toEqual([
      "audit-code", "audit-security", "验证", "决策",
    ]);
    expect(displayStepMeta(cycle.slices[0]).label).toBe("进行中");
  });

  it("uses logical_step_id verify/decide mappings and falls back safely for legacy rows", () => {
    const verify = buildWorkflowViewModel({
      workflow_id: "W-VERIFY",
      task_id: "T-VERIFY",
      loops: [{
        loop_item_id: "L1", cycles: ["c1"], body: ["verify"],
        concurrency: "serial",
      }],
      cycles: [{ cycle_key: "c1", loop_item_id: "L1", status: "running" }],
      slices: [{
        step_id: "sl_hash_verify", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "verify", slice_kind: "loop_body", status: "running",
      }],
    }, null);
    expect(verify.loops[0].cycles[0].phase_label).toBe("验证");

    const legacy = buildWorkflowViewModel({
      workflow_id: "W-LEGACY",
      task_id: "T-LEGACY",
      loops: [{
        loop_item_id: "L1", cycles: ["c1"], body: [],
        concurrency: "serial",
      }],
      cycles: [{ cycle_key: "c1", loop_item_id: "L1", status: "pending" }],
      slices: [{
        step_id: "sl_0000000000000000", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "sl_0000000000000000", slice_kind: "loop_body",
        status: "pending",
      }],
    }, null);
    expect(legacy.loops[0].cycles[0].phase_label).toBe("执行");
    expect(legacy.loops[0].current_phase).toBe("执行");
    expect(legacy.loops[0].cycles[0].phases.map((phase) => phase.label))
      .toEqual(["执行"]);

    // Backend read model falls back logical_step_id to the full step id on
    // legacy rows; recover the readable legacy suffix instead of showing it.
    const dotted = buildWorkflowViewModel({
      workflow_id: "W-DOTTED",
      task_id: "T-DOTTED",
      loops: [{
        loop_item_id: "L1", cycles: ["c1"], body: [],
        concurrency: "serial",
      }],
      cycles: [{ cycle_key: "c1", loop_item_id: "L1", status: "pending" }],
      slices: [{
        step_id: "L1.c1.reproduce", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "L1.c1.reproduce", slice_kind: "loop_body",
        status: "pending",
      }],
    }, null);
    expect(dotted.loops[0].cycles[0].phase_label).toBe("reproduce");
  });
});
