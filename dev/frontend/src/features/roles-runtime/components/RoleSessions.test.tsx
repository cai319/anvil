// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type Role, type RoleRuntimeStatus, type Task, type TaskRoleState } from "../../../app/api";
import { queries } from "../../../app/queries";
import { RoleSessions } from "./RoleSessions";

const task = {
  id: "T1",
  title: "多迭代任务",
  status: "in_progress",
  planner: null,
  assignees: ["dev"],
  role_claims: [],
  updated_at: "2026-12-18T00:00:00Z",
} as unknown as Task;

const roles = [{ slug: "dev", display_name: "开发" }] as unknown as Role[];

const workflow = {
  id: "W1",
  status: "running",
  steps: [
    { step_id: "A.execute", role_slug: "dev", cycle_key: "A", status: "running" },
    { step_id: "B.execute", role_slug: "dev", cycle_key: "B", status: "pending" },
  ],
}; // structurally accepted by RoleSessions (WorkflowHeaderInput)

const runtime = {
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
} as unknown as RoleRuntimeStatus;

function serverState(overrides: Record<string, unknown>): TaskRoleState {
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

function renderSessions(focus: { role: string; sliceKey: string | null; runId?: string | null; sliceId?: string | null } | null,
  roleStates: Record<string, TaskRoleState> = {}) {
  return render(
    <RoleSessions
      task={task}
      roles={roles}
      workflow={workflow as never}
      roleStates={roleStates}
      focus={focus}
    />,
  );
}

describe("RoleSessions per-cycle role state", () => {
  beforeEach(() => {
    vi.spyOn(queries, "taskRuns").mockResolvedValue([]);
    vi.spyOn(queries, "roleRuntimes").mockResolvedValue([runtime]);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it.each([null, "same"])("opens the exact historical Run with cycle %s", async (sliceKey) => {
    const r = { role_slug: "dev", cycle_key: sliceKey, status: "done", step_id: "A" };
    vi.mocked(queries.taskRuns).mockResolvedValue([
      { ...r, id: "R-A", started_at: "2026-01-02" },
      { ...r, id: "old", started_at: "2026-01-01" },
    ] as never);
    const states = vi.spyOn(api, "getTaskRoleStates").mockResolvedValue({ task_id: "T1", roles: [] });
    vi.spyOn(api, "listRunSubagents").mockResolvedValue([]);
    vi.spyOn(api, "getRunTimeline").mockResolvedValue([]);
    vi.spyOn(api, "getRunContextManifest").mockResolvedValue([]);
    const logs = vi.spyOn(api, "getRunLog").mockResolvedValue({ exists: true, content: "old log" } as never);
    renderSessions({ role: "dev", sliceKey, sliceId: "A", runId: "old" });
    expect(await screen.findByText("old log")).toBeTruthy();
    expect(states).toHaveBeenCalledWith("T1", expect.objectContaining({ sliceId: "A" }));
    expect(logs.mock.calls.map(([id]) => id)).toEqual(["old"]);
  });

  it("does not substitute another Run when the requested one is missing", async () => {
    vi.mocked(queries.taskRuns).mockResolvedValue([{ role_slug: "dev", id: "R-A", cycle_key: "A" }] as never);
    vi.spyOn(api, "getTaskRoleStates").mockResolvedValue({ task_id: "T1", roles: [] });
    const logs = vi.spyOn(api, "getRunLog");
    renderSessions({ role: "dev", sliceKey: "A", sliceId: "A", runId: "missing" });
    expect(await screen.findByText("所选会话不可用")).toBeTruthy();
    expect(logs).not.toHaveBeenCalled();
  });

  it("fetches a focused role state for cycle B and shows busy_other_cycle with cycle A/step", async () => {
    const getStates = vi.spyOn(api, "getTaskRoleStates").mockResolvedValue({
      task_id: "T1",
      roles: [serverState({
        state: "busy_other_cycle", working_here: false,
        busy_other_cycle: true, working_cycle_key: "A",
        working_step_id: "A.execute",
      })],
    });
    renderSessions({ role: "dev", sliceKey: "B" });

    expect(await screen.findByText("在其它迭代执行")).toBeTruthy();
    expect(getStates).toHaveBeenCalledWith(
      "T1", expect.objectContaining({ cycleKey: "B" }),
    );
    const text = document.body.textContent ?? "";
    expect(text).toContain("迭代 A");
    expect(text).toContain("步骤 A.execute");
    expect(screen.queryByText("待办")).toBeNull();
    expect(text).not.toContain("待办 · 尚未开始");
  });

  it("shows working when the focused cycle matches the runtime cycle", async () => {
    const getStates = vi.spyOn(api, "getTaskRoleStates").mockResolvedValue({
      task_id: "T1",
      roles: [serverState({})],
    });
    renderSessions({ role: "dev", sliceKey: "A" });

    expect(await screen.findByText("进行中")).toBeTruthy();
    expect(getStates).toHaveBeenCalledWith(
      "T1", expect.objectContaining({ cycleKey: "A" }),
    );
    const text = document.body.textContent ?? "";
    expect(text).toContain("迭代 A");
    expect(text).toContain("步骤 A.execute");
  });

  it("does not blindly reuse task-level working state when focused on another cycle", async () => {
    vi.spyOn(api, "getTaskRoleStates").mockRejectedValue(new Error("focus unavailable"));
    renderSessions({ role: "dev", sliceKey: "B" }, {
      dev: serverState({}),
    });

    expect(await screen.findByText("在其它迭代执行")).toBeTruthy();
    const text = document.body.textContent ?? "";
    expect(text).toContain("迭代 A");
    expect(text).toContain("步骤 A.execute");
    expect(screen.queryByText("进行中")).toBeNull();
  });

  it("keeps default task-level display working with the actual cycle and step", async () => {
    renderSessions(null, { dev: serverState({}) });
    await waitFor(() => expect(screen.getByText("进行中")).toBeTruthy());
    const text = document.body.textContent ?? "";
    expect(text).toContain("迭代 A");
    expect(text).toContain("步骤 A.execute");
  });
});
