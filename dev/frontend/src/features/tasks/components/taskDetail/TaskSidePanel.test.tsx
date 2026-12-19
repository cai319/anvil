// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type Role, type RoleRuntimeStatus, type RunSummary, type Task, type TaskDispatch, type TaskRoleState } from "../../../../app/api";
import type { WorkflowHeaderInput } from "../../../workflow/api/workflows";
import { buildTaskRoleLive } from "../../model/taskRoleLive";
import type { TaskDetailSideModel } from "../../model/taskDetailModels";
import { TaskSidePanel } from "./TaskSidePanel";

const role = { slug: "dev", display_name: "开发" } as unknown as Role;

const task = {
  id: "T1",
  title: "多迭代任务",
  status: "in_progress",
  assignee: "dev",
  assignees: ["dev"],
  role_claims: [],
  acceptance: [],
  scope_paths: [],
  tags: [],
  knowledge_repos: [],
  updated_at: "2026-12-18T00:00:00Z",
} as unknown as Task;

const workflow = {
  id: "W1",
  status: "running",
  steps: [
    { step_id: "A.execute", role_slug: "dev", cycle_key: "A", status: "running" },
  ],
} as unknown as WorkflowHeaderInput;

const runtime = {
  role_slug: "dev",
  alive: true,
  status: "busy",
  current_task_id: "T1",
  current_run_id: "R-A",
  current_step_id: "A.execute",
  current_cycle_key: "A",
  context_task_id: "T1",
  context_cycle_key: "B",
  context_key: "T1::slice::B.execute",
  switching: false,
  queue_len: 0,
  queue: [],
  queue_tasks: [],
  queue_contexts: [],
  active_subagents: [],
  contexts: [{
    context_key: "T1::slice::B.execute",
    task_id: "T1",
    cycle_key: "B",
    task_title: "多迭代任务",
    has_session: true,
    context_tokens: 10,
    status: "idle",
  }],
} as unknown as RoleRuntimeStatus;

function renderPanel(roleStates: Record<string, TaskRoleState>) {
  const live = buildTaskRoleLive({
    task,
    slug: "dev",
    runtime,
    workflow,
    relatedTaskIds: ["T1"],
    runs: [] as RunSummary[],
    dispatches: [] as TaskDispatch[],
    roleStates,
    roles: [role],
  });
  const model = {
    task,
    findingSummary: null,
    roles: [role],
    roleLiveFor: () => live,
    panel: { toggle: () => {} },
    descRef: { current: null },
    descOpen: false,
    descOverflow: false,
    setDescOpen: () => {},
    liveSlugs: ["dev"],
    refresh: async () => {},
    setTask: () => {},
    selectTab: () => {},
  } as unknown as TaskDetailSideModel;
  return render(<TaskSidePanel model={model} />);
}

describe("TaskSidePanel role cycle attribution", () => {
  beforeEach(() => {
    vi.spyOn(api, "getTaskKnowledgeRepos").mockResolvedValue({
      repos: [], locked: false, state: null, scope: { repos: null },
    } as never);
    vi.spyOn(api, "listKnowledgeRepos").mockResolvedValue({ repos: [] } as never);
    vi.spyOn(api, "listTaskKnowledge").mockResolvedValue([] as never);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows the role's real working cycle and step, not the stale context slot", async () => {
    renderPanel({
      dev: {
        role_slug: "dev",
        state: "working",
        queued: 0,
        working_here: true,
        busy_elsewhere: false,
        busy_other_cycle: false,
        working_cycle_key: "A",
        current_cycle_key: "A",
        working_step_id: "A.execute",
      } as unknown as TaskRoleState,
    });
    expect(await screen.findByText("进行中")).toBeTruthy();
    const text = document.body.textContent ?? "";
    expect(text).toContain("迭代 A");
    expect(text).toContain("步骤 A.execute");
    expect(text).not.toContain("迭代 B");
    // Issue-board collaboration shortcut stays removed; role status remains visible.
    expect(screen.queryByText("问题板")).toBeNull();
  });

  it("shows busy_other_cycle label and cycle/step detail", async () => {
    renderPanel({
      dev: {
        role_slug: "dev",
        state: "busy_other_cycle",
        queued: 0,
        working_here: false,
        busy_elsewhere: false,
        busy_other_cycle: true,
        working_cycle_key: "A",
        current_cycle_key: "A",
        working_step_id: "A.execute",
      } as unknown as TaskRoleState,
    });
    expect(await screen.findByText("在其它迭代执行")).toBeTruthy();
    const text = document.body.textContent ?? "";
    expect(text).toContain("迭代 A");
    expect(text).toContain("步骤 A.execute");
  });
});
