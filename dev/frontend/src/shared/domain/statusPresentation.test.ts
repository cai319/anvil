import { describe, expect, expectTypeOf, it } from "vitest";
import {
  CLAIM_STATUSES,
  DISPATCH_STATUSES,
  ROLE_RUNTIME_STATUSES,
  RUN_STATUSES,
  STATUS_VOCABULARY,
  TASK_ROLE_STATES,
  TASK_STATUSES,
  WORKFLOW_STATUSES,
  WORKFLOW_STEP_STATUSES,
  type DispatchStatus,
  type RunStatus,
  type TaskRoleState,
  type TaskStatus,
  type WorkflowStatus,
  type WorkflowStepStatus,
} from "../../generated/statusVocabulary";
import * as presentation from "./statusPresentation";
import {
  DISPATCH_STATUS_META,
  TASK_STATUS_META,
  normalizeWorkflowStatus,
  runStatusLabel,
  runStatusShortLabel,
  workflowStatusLabel,
} from "./statusPresentation";
import { STATUS_META } from "../../features/workflow/model/workflowViewModel";
import {
  globalRoleState,
  legacyStatusTone,
  roleStatusFromServer,
  taskRoleState,
  workflowStepTone,
} from "./roleStatus";

/**
 * Ticket #171 (contract phase): the generated module is the only place that
 * declares the status values. This suite pins that vocabulary and the
 * presentation mappings that derive from it; a second status list would be a
 * regression.
 */
describe("the generated vocabulary is the single source of status values", () => {
  it("pins every vocabulary", () => {
    expect(TASK_STATUSES).toEqual(["todo", "in_progress", "in_review", "done", "closed"]);
    expect(RUN_STATUSES).toEqual([
      "created",
      "projecting",
      "running",
      "submitted",
      "reviewing",
      "suspended",
      "completed",
      "failed",
      "abandoned",
    ]);
    expect(WORKFLOW_STATUSES).toEqual(["running", "done", "terminated"]);
    expect(WORKFLOW_STEP_STATUSES).toEqual([
      "pending",
      "running",
      "submitted",
      "approved",
      "rejected",
      "failed",
      "skipped",
    ]);
    expect(CLAIM_STATUSES).toEqual([
      "pending",
      "working",
      "submitted",
      "released",
      "approved",
    ]);
    expect(ROLE_RUNTIME_STATUSES).toEqual(["starting", "idle", "busy", "dead"]);
    expect(TASK_ROLE_STATES).toEqual([
      "working",
      "busy_other_cycle",
      "closed",
      "done",
      "rework",
      "failed",
      "queued",
      "retry",
      "waiting_human",
      "not_involved",
      "released",
      "return_pending",
      "idle",
      "todo",
    ]);
  });

  it("exposes one aggregate mapping keyed by domain", () => {
    expect(STATUS_VOCABULARY.task).toBe(TASK_STATUSES);
    expect(STATUS_VOCABULARY.run).toBe(RUN_STATUSES);
    expect(STATUS_VOCABULARY.workflow).toBe(WORKFLOW_STATUSES);
    expect(STATUS_VOCABULARY.step).toBe(WORKFLOW_STEP_STATUSES);
    expect(STATUS_VOCABULARY.claim).toBe(CLAIM_STATUSES);
    expect(STATUS_VOCABULARY.roleRuntime).toBe(ROLE_RUNTIME_STATUSES);
    expect(STATUS_VOCABULARY.taskRoleState).toBe(TASK_ROLE_STATES);
    expect(STATUS_VOCABULARY.sandboxJob).toEqual([
      "queued",
      "waiting_approval",
      "running",
      "succeeded",
      "failed",
      "canceled",
      "rejected",
    ]);
    expect(STATUS_VOCABULARY.dispatch).toEqual([
      "none",
      "open",
      "return_ready",
      "returning",
      "returned",
      "no_return",
      "cancelled",
    ]);
  });

  it("derives dispatch labels from the generated union, not a local list", () => {
    expect(Object.keys(DISPATCH_STATUS_META).sort()).toEqual(
      [...DISPATCH_STATUSES].sort(),
    );
    expectTypeOf<keyof typeof DISPATCH_STATUS_META>().toEqualTypeOf<string>();
    // The exhaustive Record<DispatchStatus, ...> type is the compile-time guard.
    const expected: Record<DispatchStatus, string> = {
      none: "无派遣",
      open: "进行中",
      return_ready: "待回切",
      returning: "回切中",
      returned: "已回切",
      no_return: "不回切",
      cancelled: "已取消",
    };
    for (const status of DISPATCH_STATUSES) {
      expect(DISPATCH_STATUS_META[status].label).toBe(expected[status]);
    }
  });

  it("keeps the presentation module free of a second vocabulary list", () => {
    const arrayExports = Object.entries(presentation)
      .filter(([, value]) => Array.isArray(value))
      .map(([name]) => name);
    expect(arrayExports).toEqual([]);
  });

  it("types the presentation mappings with the generated unions", () => {
    expectTypeOf<keyof typeof TASK_STATUS_META>().toEqualTypeOf<TaskStatus>();
    expectTypeOf<ReturnType<typeof normalizeWorkflowStatus>>()
      .toEqualTypeOf<WorkflowStatus>();
    expectTypeOf<keyof typeof STATUS_META>().toEqualTypeOf<WorkflowStepStatus>();
    expectTypeOf<NonNullable<Parameters<typeof taskRoleState>[0]["runStatus"]>>()
      .toEqualTypeOf<RunStatus>();
    expectTypeOf<Parameters<typeof roleStatusFromServer>[0]["state"]>()
      .toEqualTypeOf<TaskRoleState>();
    expectTypeOf<NonNullable<Parameters<typeof globalRoleState>[0]["latestRunStatus"]>>()
      .toEqualTypeOf<RunStatus>();
    expectTypeOf<Parameters<typeof workflowStepTone>[0]>()
      .toEqualTypeOf<WorkflowStepStatus>();
  });
});

describe("presentation mappings cover the generated vocabulary unchanged", () => {
  it("keeps every task status label and tone", () => {
    const expected: Record<TaskStatus, { label: string; tone: string }> = {
      todo: { label: "待办", tone: "todo" },
      in_progress: { label: "进行中", tone: "in_progress" },
      in_review: { label: "待评审", tone: "in_review" },
      done: { label: "完成", tone: "done" },
      closed: { label: "已终止", tone: "closed" },
    };
    for (const status of TASK_STATUSES) {
      expect(TASK_STATUS_META[status]).toEqual(expected[status]);
    }
  });

  it("keeps every run status label and short label", () => {
    const expected: Record<RunStatus, [label: string, short: string]> = {
      created: ["已创建", "创建"],
      projecting: ["准备中", "准备"],
      running: ["运行中", "运行"],
      submitted: ["已提交", "提交"],
      reviewing: ["评审中", "评审"],
      suspended: ["等待唤醒", "等待唤醒"],
      completed: ["已完成", "完成"],
      failed: ["失败", "失败"],
      abandoned: ["已放弃", "中止"],
    };
    for (const status of RUN_STATUSES) {
      expect([runStatusLabel(status), runStatusShortLabel(status)])
        .toEqual(expected[status]);
    }
  });

  it("keeps every workflow step label", () => {
    const expected: Record<WorkflowStepStatus, string> = {
      pending: "待办",
      running: "进行中",
      submitted: "待审核",
      approved: "完成",
      rejected: "已驳回",
      failed: "失败",
      skipped: "跳过",
    };
    expect(Object.keys(STATUS_META)).toEqual([...WORKFLOW_STEP_STATUSES]);
    for (const status of WORKFLOW_STEP_STATUSES) {
      expect(STATUS_META[status].label).toBe(expected[status]);
    }
  });

  it("keeps every task-role state label and tone", () => {
    const expected: Record<TaskRoleState, [label: string, tone: string]> = {
      working: ["进行中", "orange"],
      busy_other_cycle: ["在其它迭代执行", "orange"],
      closed: ["已终止", "gray"],
      done: ["完成", "green"],
      rework: ["返工", "red"],
      failed: ["失败", "red"],
      queued: ["排队中", "red"],
      retry: ["等待重试", "red"],
      waiting_human: ["等待人工", "yellow"],
      not_involved: ["未参与", "gray"],
      released: ["已释放", "gray"],
      return_pending: ["等待回切", "orange"],
      idle: ["空闲", "green"],
      todo: ["待办", "gray"],
    };
    for (const state of TASK_ROLE_STATES) {
      const mapped = roleStatusFromServer({
        state,
        queued: 0,
        working_here: false,
        busy_elsewhere: false,
      });
      expect(mapped.key).toBe(state);
      expect([mapped.label, mapped.tone]).toEqual(expected[state]);
    }
  });

  it("keeps the legacy claim and role-runtime tones", () => {
    for (const status of CLAIM_STATUSES) {
      expect(legacyStatusTone(status)).toBeDefined();
    }
    expect(ROLE_RUNTIME_STATUSES.map(legacyStatusTone)).toEqual([
      "gray",
      "green",
      "red",
      "gray",
    ]);
  });

  it("tones every generated workflow step status", () => {
    expect(WORKFLOW_STEP_STATUSES.map(workflowStepTone)).toEqual([
      "gray",
      "orange",
      "yellow",
      "green",
      "red",
      "red",
      "gray",
    ]);
  });
});

describe("workflow status presentation", () => {
  it("labels the real workflow states", () => {
    expect(normalizeWorkflowStatus("running")).toBe("running");
    expect(normalizeWorkflowStatus("done")).toBe("done");
    expect(normalizeWorkflowStatus("terminated")).toBe("terminated");
    expect(workflowStatusLabel("running", "in_progress")).toBe("推进中");
    expect(workflowStatusLabel("done", "done")).toBe("已完成");
    expect(workflowStatusLabel("done", "in_review")).toBe("已完成 · 等待最终评审");
    expect(workflowStatusLabel("terminated", "closed")).toBe("已终止 · 历史执行");
  });

  it("treats the non-existent failed status as terminated", () => {
    expect(normalizeWorkflowStatus("failed")).toBe("terminated");
    expect(workflowStatusLabel("failed", "closed")).toBe("已终止 · 历史执行");
    expect(workflowStatusLabel("failed", "closed")).not.toContain("失败");
  });

  it("falls back to terminated for unknown or missing statuses", () => {
    expect(normalizeWorkflowStatus("bogus")).toBe("terminated");
    expect(normalizeWorkflowStatus(null)).toBe("terminated");
    expect(normalizeWorkflowStatus(undefined)).toBe("terminated");
  });
});
