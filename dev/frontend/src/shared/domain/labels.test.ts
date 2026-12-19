import { describe, expect, expectTypeOf, it } from "vitest";
import {
  SLICE_STATUSES,
  WORKFLOW_STATUSES,
  type CycleStatus,
  type SliceStatus,
  type WorkflowStatus,
} from "./vocabulary";
import {
  BLOCKED_REASON_META,
  CYCLE_STATUS_META,
  TASK_STATUS_META,
  WORKFLOW_STATUS_META,
  blockedReasonLabel,
  cycleStatusMeta,
  normalizeWorkflowStatus,
  sliceStatusMeta,
  workflowStatusLabel,
  workflowStatusMeta,
} from "./labels";
import { BLOCKED_REASONS, type BlockedReason } from "./vocabulary";

describe("shared domain labels", () => {
  it("keeps task labels/tones keyed by the generated TaskStatus union", () => {
    expect(TASK_STATUS_META).toEqual({
      todo: { label: "待办", tone: "todo" },
      in_progress: { label: "进行中", tone: "in_progress" },
      in_review: { label: "待评审", tone: "in_review" },
      done: { label: "完成", tone: "done" },
      closed: { label: "已终止", tone: "closed" },
    });
  });

  it("maps every persisted slice status to one label/tone", () => {
    expect(Object.keys(sliceStatusMeta("pending"))).toEqual(["label", "tone"]);
    const expected: Record<SliceStatus, { label: string; tone: string }> = {
      pending: { label: "待办", tone: "gray" },
      running: { label: "进行中", tone: "orange" },
      submitted: { label: "待审核", tone: "yellow" },
      approved: { label: "完成", tone: "green" },
      rejected: { label: "已驳回", tone: "red" },
      failed: { label: "失败", tone: "red" },
      skipped: { label: "跳过", tone: "gray" },
    };
    for (const status of SLICE_STATUSES) {
      expect(sliceStatusMeta(status)).toEqual(expected[status]);
    }
    expect(sliceStatusMeta("bogus")).toEqual({ label: "bogus", tone: "gray" });
  });

  it("maps every persisted cycle status to one label/tone", () => {
    const expected: Record<CycleStatus, { label: string; tone: string }> = {
      planned: { label: "待发布", tone: "gray" },
      published: { label: "已发布", tone: "green" },
      rejected: { label: "已驳回", tone: "red" },
    };
    expect(Object.keys(CYCLE_STATUS_META)).toEqual(["planned", "published", "rejected"]);
    for (const status of Object.keys(expected) as CycleStatus[]) {
      expect(cycleStatusMeta(status)).toEqual(expected[status]);
    }
  });

  it("keeps persisted workflow status metadata and legacy normalizer", () => {
    for (const status of WORKFLOW_STATUSES) {
      expect(WORKFLOW_STATUS_META[status].label).toBeTruthy();
      expect(WORKFLOW_STATUS_META[status].tone).toBeTruthy();
    }
    expect(workflowStatusMeta("running")).toMatchObject({ label: "进行中" });
    expect(workflowStatusMeta("done")).toMatchObject({ label: "完成" });
    expect(workflowStatusMeta("terminated")).toMatchObject({ label: "已终止" });
    expect(workflowStatusMeta("bogus")).toEqual({ label: "bogus", tone: "gray" });
    expect(normalizeWorkflowStatus("failed")).toBe("terminated");
    expect(workflowStatusLabel("done", "in_review")).toBe("已完成 · 等待最终评审");
  });

  it("maps every derived Blocked(reason) to a human label", () => {
    expect(Object.keys(BLOCKED_REASON_META)).toEqual([...BLOCKED_REASONS]);
    for (const reason of BLOCKED_REASONS) {
      expect(blockedReasonLabel(reason)).toBeTruthy();
    }
    expect(blockedReasonLabel("failed_dependency")).toBe("依赖失败");
    expect(blockedReasonLabel("lane_barrier")).toBe("同轨道前序阻塞");
    expect(blockedReasonLabel("cycle_gate")).toBe("迭代门禁未满足");
    expect(blockedReasonLabel("retry_backoff")).toBe("等待重试退避");
    expect(blockedReasonLabel("awaiting_human")).toBe("等待人工处理");
    expect(blockedReasonLabel("role_busy")).toBe("角色忙碌");
    expect(blockedReasonLabel("runtime_busy")).toBe("运行时忙碌");
    expect(blockedReasonLabel("budget")).toBe("预算受限");
    expect(blockedReasonLabel("dependency")).toBe("等待依赖完成");
  });

  it("types the maps with the shared domain unions", () => {
    expectTypeOf<keyof typeof CYCLE_STATUS_META>().toEqualTypeOf<CycleStatus>();
    expectTypeOf<keyof typeof BLOCKED_REASON_META>().toEqualTypeOf<BlockedReason>();
    expectTypeOf<keyof typeof TASK_STATUS_META>()
      .toEqualTypeOf<import("./vocabulary").TaskStatus>();
    expectTypeOf<Parameters<typeof workflowStatusMeta>[0]>().toEqualTypeOf<unknown>();
    expectTypeOf<Parameters<typeof workflowStatusLabel>[0]>().toEqualTypeOf<unknown>();
    expectTypeOf<Parameters<typeof workflowStatusLabel>[1]>()
      .toEqualTypeOf<import("./vocabulary").TaskStatus>();
    expectTypeOf<ReturnType<typeof normalizeWorkflowStatus>>()
      .toEqualTypeOf<WorkflowStatus>();
  });
});
