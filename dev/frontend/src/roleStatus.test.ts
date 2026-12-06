import { describe, expect, it } from "vitest";
import type { Task, Workflow, WorkflowStep } from "./api/client";
import { taskRoleState } from "./roleStatus";

const task = { id: "T1", status: "in_progress", role_claims: [] } as unknown as Task;

function workflowWith(step: Partial<WorkflowStep>): Workflow {
  const steps = [{
    workflow_id: "W",
    step_id: "S1",
    title: "x",
    role_slug: "dev",
    status: "pending",
    depends_on: [],
    acceptance: [],
    gate: false,
    nudge_count: 0,
    recovery_count: 0,
    kind: "task",
    on_reject: [],
    max_rework: 0,
    ...step,
  }] as unknown as WorkflowStep[];
  return { status: "running", steps } as unknown as Workflow;
}

describe("taskRoleState", () => {
  it("treats a failed step as failed", () => {
    const status = taskRoleState({
      task,
      role: "dev",
      workflow: workflowWith({ status: "failed" }),
    });
    expect(status.key).toBe("failed");
  });

  it("treats rework-exhausted as waiting for a human, not agent failure", () => {
    const status = taskRoleState({
      task,
      role: "dev",
      workflow: workflowWith({
        status: "failed",
        failure_reason: "rework_exhausted",
      }),
    });
    expect(status.key).toBe("waiting_human");
  });
});
