import { describe, expect, it } from "vitest";
import type { Task, Workflow, WorkflowStep } from "../../app/api";
import type { WorkflowSummary } from "../../features/workflow/api/workflows";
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

  it("derives the same role state from the compact workflow summary", () => {
    const summary = {
      status: "running",
      steps: [{
        workflow_id: "W1",
        step_id: "S1",
        title: "x",
        role_slug: "dev",
        status: "failed",
        kind: "task",
        gate: false,
        slice_kind: "plain",
        cycle_key: "S1",
        loop_item_id: null,
        logical_step_id: "S1",
        parent_slice_id: null,
        source_step_id: null,
        slice_index: 0,
        depends_on: [],
        on_reject: [],
        run_id: null,
        subagent_hint: false,
        verifier_role: null,
        reviewer: null,
        recovery_count: 2,
        next_retry_at: null,
        failure_reason: "rework_exhausted",
        decision_authority: "",
        risk_level: "normal",
        updated_at: "2026-12-15T00:00:00Z",
        waiting_for_human: false,
        waiting_reason: null,
        waiting_since: null,
      }],
    } as unknown as WorkflowSummary;
    const status = taskRoleState({ task, role: "dev", workflow: summary });
    expect(status.key).toBe("waiting_human");
  });
});
