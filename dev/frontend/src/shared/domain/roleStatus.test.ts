import { describe, expect, it } from "vitest";
import type { Task, Workflow, WorkflowStep } from "../../app/api";
import type { WorkflowSummary } from "../../features/workflow/api/workflows";
import {
  roleLiveDetail, roleLiveIdentity, roleStatusFromServer, taskRoleState,
} from "./roleStatus";

const task = { id: "T1", status: "in_progress", role_claims: [] } as unknown as Task;

function workflowWith(step: Partial<WorkflowStep>, extra: Partial<WorkflowStep>[] = []): Workflow {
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
    cycle_key: "S1",
    ...step,
  }, ...extra] as unknown as WorkflowStep[];
  return { status: "running", steps } as unknown as Workflow;
}

const cycleWorkflow = workflowWith(
  { step_id: "A.execute", cycle_key: "A", status: "running" },
  [{ workflow_id: "W", step_id: "B.execute", title: "y", role_slug: "dev",
    status: "pending", depends_on: [], acceptance: [], gate: false,
    nudge_count: 0, recovery_count: 0, kind: "task", on_reject: [],
    max_rework: 0, cycle_key: "B" } as unknown as WorkflowStep],
);

function busyRuntime(cycle = "A", step = "A.execute") {
  return {
    role_slug: "dev",
    alive: true,
    status: "busy",
    current_task_id: "T1",
    current_run_id: "R-A",
    current_step_id: step,
    current_cycle_key: cycle,
    context_task_id: "T1",
    context_cycle_key: cycle,
    context_key: "T1::slice::A.execute",
    switching: false,
    queue_len: 0,
    queue: [],
    queue_tasks: [],
    queue_contexts: [],
    active_subagents: [],
    contexts: [],
  } as unknown as Parameters<typeof taskRoleState>[0]["runtime"];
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

describe("taskRoleState cycle focus", () => {
  it("reports working when the runtime cycle matches the focused cycle", () => {
    const status = taskRoleState({
      task, role: "dev", workflow: cycleWorkflow,
      runtime: busyRuntime("A"), sliceKey: "A", focusCycleKey: "A",
    });
    expect(status.key).toBe("working");
    expect(status.workingHere).toBe(true);
    expect(status.busyOtherCycle).toBe(false);
    expect(status.workingCycleKey).toBe("A");
    expect(status.workingStepId).toBe("A.execute");
    expect(status.detail).toContain("迭代 A");
    expect(status.detail).toContain("步骤 A.execute");
  });

  it("reports busy_other_cycle when the runtime is on another cycle of the same task", () => {
    const status = taskRoleState({
      task, role: "dev", workflow: cycleWorkflow,
      runtime: busyRuntime("A"), sliceKey: "B", focusCycleKey: "B",
    });
    expect(status.key).toBe("busy_other_cycle");
    expect(status.workingHere).toBe(false);
    expect(status.busyOtherCycle).toBe(true);
    expect(status.workingCycleKey).toBe("A");
    expect(status.workingStepId).toBe("A.execute");
    expect(status.label).toBe("在其它迭代执行");
    expect(status.detail).toContain("迭代 A");
    expect(status.detail).toContain("步骤 A.execute");
    expect(status.detail).not.toContain("迭代 B");
  });

  it("keeps other-task busy as busy_elsewhere, not busy_other_cycle", () => {
    const runtime = { ...busyRuntime("A"), current_task_id: "T2",
      context_task_id: "T2" } as unknown as Parameters<typeof taskRoleState>[0]["runtime"];
    const status = taskRoleState({
      task, role: "dev", workflow: cycleWorkflow,
      runtime, sliceKey: "B", focusCycleKey: "B",
    });
    expect(status.key).toBe("not_involved");
    expect(status.busyElsewhere).toBe(true);
    expect(status.busyOtherCycle).toBe(false);
  });

  it("does not fabricate working without runtime occupancy", () => {
    const pending = taskRoleState({
      task, role: "dev", workflow: cycleWorkflow, sliceKey: "B", focusCycleKey: "B",
    });
    expect(pending.key).toBe("todo");
    expect(pending.workingHere).toBe(false);
    expect(pending.busyOtherCycle).toBe(false);
    const runningWithoutRuntime = taskRoleState({
      task, role: "dev", workflow: cycleWorkflow, sliceKey: "A", focusCycleKey: "A",
    });
    expect(runningWithoutRuntime.key).toBe("not_involved");
    const missing = taskRoleState({
      task, role: "dev", workflow: cycleWorkflow, sliceKey: "C", focusCycleKey: "C",
    });
    expect(missing.key).toBe("not_involved");
  });

  it("matches server-style working cycle and step display", () => {
    const working = roleStatusFromServer({
      state: "working", queued: 0, working_here: true, busy_elsewhere: false,
      working_cycle_key: "A", working_step_id: "A.execute",
    });
    expect(working.detail).toContain("迭代 A");
    expect(working.detail).toContain("步骤 A.execute");
    const other = roleStatusFromServer({
      state: "busy_other_cycle", queued: 0, working_here: false,
      busy_elsewhere: false, busy_other_cycle: true,
      working_cycle_key: "A", working_step_id: "A.execute",
    });
    expect(other.key).toBe("busy_other_cycle");
    expect(other.label).toBe("在其它迭代执行");
    expect(other.detail).toContain("迭代 A");
    expect(other.detail).toContain("步骤 A.execute");
  });

  it("shares working cycle/step resolution and detail append for live rows", () => {
    const working = roleStatusFromServer({
      state: "working", queued: 0, working_here: true, busy_elsewhere: false,
      working_cycle_key: "A", working_step_id: "A.execute",
    });
    const identity = roleLiveIdentity({
      state: working,
      serverState: { working_cycle_key: "B", working_step_id: "B.step" },
      runtime: { current_cycle_key: "C", current_step_id: "C.step" },
    });
    expect(identity).toEqual({ workingCycle: "A", workingStep: "A.execute" });
    const detail = roleLiveDetail({
      detail: "正在本任务工作",
      state: working,
      serverState: { working_cycle_key: "A", working_step_id: "A.execute" },
    });
    expect(detail).toBe("正在本任务工作 · 迭代 A · 步骤 A.execute");

    const other = roleStatusFromServer({
      state: "busy_other_cycle", queued: 0, working_here: false,
      busy_elsewhere: false, busy_other_cycle: true,
      working_cycle_key: "A", working_step_id: "A.execute",
    });
    const otherDetail = roleLiveDetail({
      detail: "在其它迭代执行", state: other,
      serverState: { working_cycle_key: "A", working_step_id: "A.execute" },
    });
    expect(otherDetail).toContain("迭代 A");
    expect(otherDetail).toContain("步骤 A.execute");
  });
});
