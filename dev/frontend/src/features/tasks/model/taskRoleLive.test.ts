import { describe, expect, it } from "vitest";
import type { Role, RoleRuntimeStatus, RunSummary, Task, TaskDispatch, TaskRoleState } from "../../../app/api";
import type { WorkflowHeaderInput } from "../../workflow/api/workflows";
import { buildTaskRoleLive } from "./taskRoleLive";

const task = {
  id: "T1",
  status: "in_progress",
  role_claims: [],
  assignees: ["dev"],
} as unknown as Task;

const workflow = {
  id: "W1",
  status: "running",
  steps: [
    { step_id: "A.execute", role_slug: "dev", cycle_key: "A", status: "running" },
    { step_id: "B.execute", role_slug: "dev", cycle_key: "B", status: "pending" },
  ],
} as unknown as WorkflowHeaderInput;

function runtime(overrides: Partial<RoleRuntimeStatus> = {}): RoleRuntimeStatus {
  return {
    role_slug: "dev",
    alive: true,
    status: "busy",
    current_task_id: "T1",
    current_run_id: "R-A",
    current_step_id: "A.execute",
    current_cycle_key: "A",
    context_task_id: "T1",
    context_cycle_key: "A",
    context_key: "T1::slice::A.execute",
    switching: false,
    queue_len: 0,
    queue: [],
    queue_tasks: [],
    queue_contexts: [],
    active_subagents: [],
    contexts: [],
    ...overrides,
  } as unknown as RoleRuntimeStatus;
}

function roleState(overrides: Record<string, unknown>): TaskRoleState {
  return {
    role_slug: "dev",
    state: "working",
    queued: 0,
    working_here: true,
    busy_elsewhere: false,
    busy_other_cycle: false,
    working_cycle_key: "A",
    current_cycle_key: "A",
    working_step_id: "A.execute",
    ...overrides,
  } as unknown as TaskRoleState;
}

function live(
  roleStates: Record<string, TaskRoleState>,
  rt: RoleRuntimeStatus | undefined = runtime(),
) {
  return buildTaskRoleLive({
    task,
    slug: "dev",
    runtime: rt,
    workflow,
    relatedTaskIds: ["T1"],
    runs: [] as RunSummary[],
    dispatches: [] as TaskDispatch[],
    roleStates,
    roles: [] as Role[],
  });
}

describe("buildTaskRoleLive", () => {
  it("shows the real working cycle and step from the server state, not a stale context slot", () => {
    const rt = runtime({
      context_key: "T1::slice::B.execute",
      context_cycle_key: "B",
      contexts: [{
        context_key: "T1::slice::B.execute",
        task_id: "T1",
        cycle_key: "B",
        task_title: "任务",
        has_session: true,
        context_tokens: 10,
        status: "idle",
      }] as unknown as RoleRuntimeStatus["contexts"],
    });
    const result = live({ dev: roleState({}) }, rt);
    expect(result.state.key).toBe("working");
    expect(result.detail).toContain("迭代 A");
    expect(result.detail).toContain("步骤 A.execute");
    expect(result.detail).not.toContain("迭代 B");
  });

  it("falls back to the runtime current cycle instead of a stale first context", () => {
    const rt = runtime({
      context_key: "T1::slice::B.execute",
      contexts: [{
        context_key: "T1::slice::B.execute",
        task_id: "T1",
        cycle_key: "B",
        task_title: "任务",
        has_session: true,
        context_tokens: 10,
        status: "idle",
      }] as unknown as RoleRuntimeStatus["contexts"],
    });
    const result = live({}, rt);
    expect(result.state.key).toBe("working");
    expect(result.state.workingCycleKey).toBe("A");
    expect(result.detail).toContain("迭代 A");
    expect(result.detail).toContain("步骤 A.execute");
    expect(result.detail).not.toContain("迭代 B");
  });

  it("surfaces busy_other_cycle with the other cycle and step", () => {
    const result = live({
      dev: roleState({
        state: "busy_other_cycle",
        working_here: false,
        busy_other_cycle: true,
        working_cycle_key: "A",
        working_step_id: "A.execute",
      }),
    });
    expect(result.state.key).toBe("busy_other_cycle");
    expect(result.state.label).toBe("在其它迭代执行");
    expect(result.detail).toContain("迭代 A");
    expect(result.detail).toContain("步骤 A.execute");
  });
});

it("binds child activity to the exact suspended run without masking other work", () => {
  const show = (current: string | null, state: TaskRoleState["state"]) => buildTaskRoleLive({
    task, slug: "dev", runtime: runtime({ current_run_id: current }),
    workflow: { ...workflow, run_waits: { "R-A": { activity: "subagent", held: false } } },
    relatedTaskIds: [], runs: [{ id: "R-A", role_slug: "dev", status: "suspended" } as RunSummary],
    dispatches: [], roleStates: { dev: roleState({ state }) }, roles: [],
  }).state;
  expect(show(null, "idle")).toMatchObject({ marker: "subagent", tone: "orange" });
  expect(show("R-B", "working").marker).toBeUndefined();
  expect(show(null, "waiting_human").marker).toBeUndefined();
});

it("shows verified background work during a live foreground turn without claiming suspension", () => {
  const show = (current: string, activity: "subagent" | "idle" | "delivery", status = "running") => buildTaskRoleLive({
    task, slug: "dev", runtime: runtime({ current_run_id: current }),
    workflow: { ...workflow, run_waits: { "R-A": { activity, held: true } } },
    relatedTaskIds: [], runs: [{ id: "R-A", role_slug: "dev", status } as RunSummary],
    dispatches: [], roleStates: { dev: roleState({ state: "working" }) }, roles: [],
  }).state;
  const live = show("R-A", "subagent");
  expect(live).toMatchObject({ key: "working", marker: "subagent", tone: "orange" });
  expect(live.title).not.toContain("已挂起");
  expect(live.title).toContain("仍占用前台");
  expect(show("R-A", "idle").marker).toBeUndefined();
  expect(show("R-B", "subagent").marker).toBeUndefined();
  expect(show("R-A", "delivery")).toMatchObject({
    key: "working", marker: "delivery", label: "投递中", tone: "orange",
  });
  expect(show("R-B", "delivery").marker).toBeUndefined();
  expect(show("R-A", "delivery", "suspended").marker).toBeUndefined();
});
