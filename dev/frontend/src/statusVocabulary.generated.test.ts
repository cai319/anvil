import { describe, expect, it } from "vitest";
import {
  CLAIM_STATUSES,
  ROLE_RUNTIME_STATUSES,
  RUN_STATUSES,
  STATUS_VOCABULARY,
  TASK_ROLE_STATES,
  TASK_STATUSES,
  WORKFLOW_STATUSES,
  WORKFLOW_STEP_STATUSES,
} from "./generated/statusVocabulary";
import {
  TASK_STATUS_META,
  runStatusLabel,
  runStatusShortLabel,
} from "./statusVocabulary";
import { normalizeWorkflowStatus } from "./workflowStatus";
import {
  legacyStatusTone,
  roleStatusFromServer,
  workflowStepTone,
} from "./roleStatus";

/**
 * Ticket #169: the generated enums mirror the backend vocabulary, and the
 * pre-existing hand-written mappings keep working unchanged alongside them.
 * These pins exist so a backend vocabulary change is a deliberate update in
 * both places during the expand phase.
 */
describe("generated status vocabulary mirrors the backend", () => {
  it("pins task/run/workflow/step/claim/role vocabularies", () => {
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
  });
});

describe("existing mappings still cover the generated vocabulary", () => {
  it("labels every generated task status", () => {
    for (const status of TASK_STATUSES) {
      expect(TASK_STATUS_META[status]).toBeDefined();
    }
  });

  it("labels every generated run status", () => {
    for (const status of RUN_STATUSES) {
      expect(runStatusLabel(status)).not.toBe(status);
      expect(runStatusShortLabel(status)).not.toBe(status);
    }
  });

  it("normalizes every generated workflow status to itself", () => {
    for (const status of WORKFLOW_STATUSES) {
      expect(normalizeWorkflowStatus(status)).toBe(status);
    }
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

  it("keeps legacy tone mapping for claim and role runtime statuses", () => {
    expect(legacyStatusTone("approved")).toBe("green");
    expect(legacyStatusTone("released")).toBe("gray");
    expect(legacyStatusTone("pending")).toBe("gray");
    expect(legacyStatusTone("busy")).toBe("red");
    expect(legacyStatusTone("idle")).toBe("green");
    expect(legacyStatusTone("starting")).toBe("gray");
    expect(legacyStatusTone("dead")).toBe("gray");
    expect(ROLE_RUNTIME_STATUSES.map(legacyStatusTone)).toEqual([
      "gray",
      "green",
      "red",
      "gray",
    ]);
  });

  it("maps every backend task-role state to the same presentation key", () => {
    for (const state of TASK_ROLE_STATES) {
      const mapped = roleStatusFromServer({
        state,
        queued: 0,
        working_here: false,
        busy_elsewhere: false,
      });
      expect(mapped.key).toBe(state);
    }
  });
});
