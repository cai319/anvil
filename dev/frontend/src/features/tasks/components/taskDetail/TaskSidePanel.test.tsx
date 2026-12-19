// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type Role, type Task } from "../../../../app/api";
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

function renderPanel() {
  const model = {
    task,
    findingSummary: null,
    roles: [role],
    roleLiveFor: () => null,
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

describe("TaskSidePanel", () => {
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

  it("does not render the removed collaboration section content", async () => {
    renderPanel();
    expect(await screen.findByText("任务档案")).toBeTruthy();
    expect(screen.queryByText("协作")).toBeNull();
    expect(screen.queryByText("问题板")).toBeNull();
    expect(screen.queryByText("参与角色")).toBeNull();
  });
});
