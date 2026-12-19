import { describe, expect, expectTypeOf, it } from "vitest";
import {
  CLAIM_STATUSES,
  DISPATCH_STATUSES,
  FINDING_STATUSES,
  INBOX_KINDS,
  ROLE_RUNTIME_STATUSES,
  RUN_STATUSES,
  STATUS_VOCABULARY,
  TASK_ROLE_STATES,
  TASK_STATUSES,
  WORKFLOW_STATUSES,
  WORKFLOW_STEP_STATUSES,
  type TaskStatus,
  type WorkflowStatus,
  type WorkflowStepStatus,
} from "../../generated/statusVocabulary";
import {
  BLOCKED_REASONS,
  CYCLE_STATUSES,
  DECISION_AUTHORITIES,
  DECISION_STATES,
  SLICE_DONE_STATUSES,
  SLICE_STATUSES,
  SLICE_TERMINAL_STATUSES,
  TASK_TERMINAL_STATUSES,
  WORKFLOW_TERMINAL_STATUSES,
  deriveVocabulary,
  type BlockedReason,
  type CycleStatus,
  type SliceStatus,
} from "./vocabulary";

/**
 * #467 C4 + #488: shared/domain/vocabulary is the single frontend vocabulary
 * table for persisted statuses and derived readiness/blocked reasons. The
 * persisted wire enums must stay identical to the backend-generated module.
 */
describe("shared domain vocabulary", () => {
  it("reuses the generated persisted statuses verbatim", () => {
    expect(SLICE_STATUSES).toBe(WORKFLOW_STEP_STATUSES);
    expect(STATUS_VOCABULARY.step).toBe(SLICE_STATUSES);
    expect(SLICE_STATUSES).toEqual([
      "pending",
      "running",
      "submitted",
      "approved",
      "rejected",
      "failed",
      "skipped",
    ]);
    expect(WORKFLOW_STATUSES).toEqual(["running", "done", "terminated"]);
    expect(TASK_STATUSES).toEqual(["todo", "in_progress", "in_review", "done", "closed"]);
    expect(RUN_STATUSES).toContain("suspended");
    expect(CLAIM_STATUSES).toContain("approved");
    expect(ROLE_RUNTIME_STATUSES).toContain("dead");
    expect(TASK_ROLE_STATES).toContain("waiting_human");
    expect(DISPATCH_STATUSES).toContain("return_ready");
    expect(FINDING_STATUSES).toContain("withdrawn");
    expect(INBOX_KINDS).toContain("finding_board");
  });

  it("pins persisted Cycle statuses to the C4 contract", () => {
    expect(CYCLE_STATUSES).toEqual(["planned", "published", "rejected"]);
  });

  it("pins derived Blocked(reason) values to the C4 contract", () => {
    expect(BLOCKED_REASONS).toEqual([
      "dependency",
      "failed_dependency",
      "lane_barrier",
      "cycle_gate",
      "retry_backoff",
      "awaiting_human",
      "role_busy",
      "runtime_busy",
      "budget",
    ]);
  });

  it("pins completion/terminal status sets to the backend rules", () => {
    expect(SLICE_DONE_STATUSES).toEqual(["approved", "skipped"]);
    expect(SLICE_TERMINAL_STATUSES).toEqual(["approved", "skipped"]);
    expect(WORKFLOW_TERMINAL_STATUSES).toEqual(["done", "terminated"]);
    expect(TASK_TERMINAL_STATUSES).toEqual(["done", "closed"]);
  });

  it("pins decision authority/state literals to the generated schema vocabulary", () => {
    expect(DECISION_AUTHORITIES).toEqual(["ai", "human", "joint", ""]);
    expect(DECISION_STATES).toEqual(["pending", "answered", "superseded", "cancelled"]);
  });

  it("exposes one aggregate table keyed by domain", () => {
    const table = deriveVocabulary();
    expect(table.slice).toBe(SLICE_STATUSES);
    expect(table.cycle).toBe(CYCLE_STATUSES);
    expect(table.workflow).toBe(WORKFLOW_STATUSES);
    expect(table.task).toBe(TASK_STATUSES);
    expect(table.blockedReason).toBe(BLOCKED_REASONS);
    expect(table.decisionAuthority).toBe(DECISION_AUTHORITIES);
    expect(table.decisionState).toBe(DECISION_STATES);
  });

  it("types the aliases against the generated unions", () => {
    expectTypeOf<SliceStatus>().toEqualTypeOf<WorkflowStepStatus>();
    expectTypeOf<CycleStatus>().toEqualTypeOf<"planned" | "published" | "rejected">();
    expectTypeOf<BlockedReason>().toEqualTypeOf<
      | "dependency"
      | "failed_dependency"
      | "lane_barrier"
      | "cycle_gate"
      | "retry_backoff"
      | "awaiting_human"
      | "role_busy"
      | "runtime_busy"
      | "budget"
    >();
    expectTypeOf<TaskStatus>().toEqualTypeOf<(typeof TASK_STATUSES)[number]>();
    expectTypeOf<WorkflowStatus>().toEqualTypeOf<(typeof WORKFLOW_STATUSES)[number]>();
  });
});
