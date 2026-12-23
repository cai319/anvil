// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { queries } from "../../../app/queries";
import { api } from "../../../app/api";
import type { TaskListPage, TaskListItem } from "../api/tasks";
import { Lobby } from "./Lobby";

vi.mock("../../../shared/live/useLiveRefresh", () => ({
  isPageVisible: () => true, useLiveRefresh: () => undefined,
}));

function page(ids: string[], more = false): TaskListPage {
  return {
    items: ids.map((id) => ({
      id, title: "任务" + id, status: "todo", tags: [], assignees: [], updated_at: "2026-01-01T00:00:00Z",
    } as unknown as TaskListItem)),
    total: ids.length + Number(more), has_more: more, next_cursor: more ? "next" : null,
  };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
  vi.spyOn(queries, "roles").mockResolvedValue([]);
  vi.spyOn(queries, "activeRuns").mockResolvedValue([]);
  vi.spyOn(queries, "channels").mockResolvedValue([]);
  vi.spyOn(queries, "roleRuntimes").mockResolvedValue([]);
  vi.spyOn(api, "getTaskRoleStatesBatch").mockResolvedValue({ tasks: {} });
  vi.spyOn(api, "getTaskStatusSummaries").mockResolvedValue([]);
  vi.spyOn(api, "listAudit").mockResolvedValue([]);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("previews locally, retains a direct link and keeps the board available", async () => {
  const fetch = vi.spyOn(queries, "tasksPage").mockResolvedValue(page(["A", "B"]));
  render(<Lobby />);
  fireEvent.click(await screen.findByRole("button", { name: "预览 任务B" }));
  expect(screen.getByText("任务详情 ↗").getAttribute("href")).toBe("/tasks/B");
  expect(screen.getByText("工作流 ↗").getAttribute("href")).toBe("/tasks/B?tab=workflow");
  fireEvent.click(screen.getByRole("button", { name: "看板" }));
  expect(screen.queryByRole("button", { name: "预览 任务B" })).toBeNull();
  expect(screen.getByText("任务B")).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(api.getTaskStatusSummaries).toHaveBeenCalledTimes(1);
  expect(api.listAudit).not.toHaveBeenCalled();
});

it("ignores a stale page after switching away and back to the same scope", async () => {
  let finish!: (data: TaskListPage) => void;
  const pending = new Promise<TaskListPage>((resolve) => { finish = resolve; });
  vi.spyOn(queries, "tasksPage")
    .mockResolvedValueOnce(page(["A"], true)).mockReturnValueOnce(pending)
    .mockResolvedValueOnce(page(["B"])).mockResolvedValueOnce(page(["C"]));
  render(<Lobby />);
  fireEvent.click(await screen.findByText(/加载更多/));
  fireEvent.click(screen.getByText("活跃"));
  await screen.findByRole("button", { name: "预览 任务B" });
  fireEvent.click(screen.getByText("全部"));
  await screen.findByRole("button", { name: "预览 任务C" });
  await act(async () => { finish(page(["STALE"])); await pending; });
  expect(screen.queryByText("任务STALE")).toBeNull();
  expect(screen.getByRole("button", { name: "预览 任务C" })).toBeTruthy();
});

it("keeps every assigned role in the preview row", async () => {
  const data = page(["A"]);
  data.items[0].assignees = ["a", "b", "c", "d", "e", "f"];
  vi.spyOn(queries, "tasksPage").mockResolvedValue(data);
  render(<Lobby />);
  const row = await screen.findByRole("button", { name: "预览 任务A" });
  expect(row.querySelectorAll(".role-avatar")).toHaveLength(6);
  expect(row.querySelector(".ledger-roles")?.textContent).toBe("");
  expect(row.querySelector(".role-avatar")?.getAttribute("title")).toContain("a ·");
});

it("keeps the selected task and independent layouts when switching styles", async () => {
  const list = vi.spyOn(queries, "tasksPage").mockResolvedValue(page(["A", "B"]));
  const ui = render(<Lobby appearance="c" />);
  fireEvent.click(await screen.findByRole("button", { name: "预览 任务B" }));
  ui.rerender(<Lobby appearance="d" />);
  expect(ui.container.querySelector(".kanban")).toBeTruthy();
  expect(screen.getByText("任务详情 ↗").getAttribute("href")).toBe("/tasks/B");
  fireEvent.click(screen.getByRole("button", { name: "预览 任务A" }));
  expect(screen.getByText("任务详情 ↗").getAttribute("href")).toBe("/tasks/A");
  ui.rerender(<Lobby appearance="c" />);
  expect(ui.container.querySelector(".task-ledger")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "看板" }));
  ui.rerender(<Lobby appearance="d" />);
  fireEvent.click(screen.getByRole("button", { name: "清单" }));
  ui.rerender(<Lobby appearance="c" />);
  expect(ui.container.querySelector(".kanban")).toBeTruthy();
  expect(list).toHaveBeenCalledTimes(1);
});
