import { describe, expect, expectTypeOf, it } from "vitest";
import {
  CLAIM_STATUSES,
  ROLE_RUNTIME_STATUSES,
  RUN_STATUSES,
  TASK_ROLE_STATES,
  TASK_STATUSES,
  WORKFLOW_STEP_STATUSES,
  type RunStatus,
  type TaskRoleState,
  type TaskStatus,
  type WorkflowStatus,
  type WorkflowStepStatus,
} from "./generated/statusVocabulary";
import {
  TASK_STATUS_COLUMNS,
  TASK_STATUS_META,
  runStatusLabel,
  runStatusShortLabel,
} from "./statusVocabulary";
import { normalizeWorkflowStatus } from "./workflowStatus";
import { STATUS_META } from "./workflowGroups";
import {
  globalRoleState,
  legacyStatusTone,
  roleStatusFromServer,
  taskRoleState,
  workflowStepTone,
} from "./roleStatus";

/**
 * Ticket #170 (migrate phase): call sites consume the generated vocabulary
 * instead of keeping their own copies. Behaviour, labels and tones must stay
 * exactly as they were.
 */
describe("call sites derive their status lists from the generated vocabulary", () => {
  it("uses the generated task vocabulary for the lobby board columns", () => {
    expect(TASK_STATUS_COLUMNS).toBe(TASK_STATUSES);
  });

  it("keeps the column type tied to the generated task status", () => {
    const first: TaskStatus | undefined = TASK_STATUS_COLUMNS[0];
    expect(first).toBe("todo");
    expectTypeOf<keyof typeof TASK_STATUS_META>().toEqualTypeOf<TaskStatus>();
    expectTypeOf<(typeof TASK_STATUS_COLUMNS)[number]>().toEqualTypeOf<TaskStatus>();
  });

  it("types the role-state inputs with the generated status unions", () => {
    expectTypeOf<NonNullable<Parameters<typeof taskRoleState>[0]["runStatus"]>>()
      .toEqualTypeOf<RunStatus>();
    expectTypeOf<Parameters<typeof roleStatusFromServer>[0]["state"]>()
      .toEqualTypeOf<TaskRoleState>();
    expectTypeOf<NonNullable<Parameters<typeof globalRoleState>[0]["latestRunStatus"]>>()
      .toEqualTypeOf<RunStatus>();
    expectTypeOf<Parameters<typeof workflowStepTone>[0]>()
      .toEqualTypeOf<WorkflowStepStatus>();
  });

  it("types the workflow mappings with the generated workflow unions", () => {
    expectTypeOf<ReturnType<typeof normalizeWorkflowStatus>>()
      .toEqualTypeOf<WorkflowStatus>();
    expectTypeOf<keyof typeof STATUS_META>().toEqualTypeOf<WorkflowStepStatus>();
  });
});

describe("migrated mappings keep their labels and tones", () => {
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
});
