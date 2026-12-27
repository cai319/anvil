// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, type Channel, type RepoCard, type TaskKnowledge, type WorkspaceKnowledge } from "../../../../app/api";
import { ChannelKnowledgeTab } from "./ChannelKnowledgeTab";
import { TaskKnowledgeTab } from "./TaskKnowledgeTab";
import { TopicKnowledgeTab } from "./TopicKnowledgeTab";

vi.mock("../../../../shared/live/useLiveRefresh", () => ({ useLiveRefresh: () => undefined }));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const channels = [{ id: "w", name: "开发" } as Channel];
const draft = { id: "k", title: "草稿", status: "proposed", kind: "insight" };
const page = <T,>(items: T[]) => ({ items, total: items.length, limit: 500, offset: 0, has_more: false });

it("keeps the workspace filter and version when retrying a channel review", async () => {
  const card = { ...draft, workspace_id: "w", version: 4 } as WorkspaceKnowledge;
  const load = vi.spyOn(api, "listAllWorkspaceKnowledge").mockResolvedValue(page([card]));
  const reject = vi.spyOn(api, "rejectWorkspaceKnowledge").mockRejectedValue(new Error("过期"));
  const approve = vi.spyOn(api, "approveWorkspaceKnowledge").mockResolvedValue(card);
  render(<ChannelKnowledgeTab channels={channels} />);
  await screen.findByText("草稿");
  expect(load).toHaveBeenCalledWith({ q: "", workspace_id: "", status: "", limit: 500 });
  fireEvent.change(screen.getByLabelText("按频道筛选"), { target: { value: "w" } });
  fireEvent.click(await screen.findByText("拒绝"));
  await screen.findByText("Error: 过期");
  expect(reject).toHaveBeenCalledWith("w", "k", 4);
  expect(load).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByText("批准"));
  await waitFor(() => expect(load).toHaveBeenCalledTimes(3));
  expect(approve).toHaveBeenCalledWith("w", "k", 4);
  expect(load).toHaveBeenLastCalledWith({ q: "", workspace_id: "w", status: "", limit: 500 });
});

it("expands a task list locally and approves using the task identity", async () => {
  const cards = Array.from({ length: 101 }, (_, i) => ({
    ...draft, id: String(i), task_id: "t", title: "草稿" + i,
  } as TaskKnowledge));
  const load = vi.spyOn(api, "listAllTaskKnowledge").mockResolvedValue(page(cards));
  const approve = vi.spyOn(api, "approveTaskKnowledge").mockResolvedValue(cards[100]);
  render(<TaskKnowledgeTab channels={channels} />);
  const more = await screen.findByText("显示更多 1 条");
  expect(load).toHaveBeenCalledWith({ q: "", workspace_id: "", status: "active", limit: 500 });
  expect(screen.queryByText("草稿100")).toBeNull();
  fireEvent.click(more);
  const last = screen.getByText("草稿100").closest("li")!;
  expect(load).toHaveBeenCalledTimes(1);
  fireEvent.click(within(last).getByText("批准"));
  await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
  expect(approve).toHaveBeenCalledWith("t", "100");
});

it("selects only queue rows and keeps the selection after a failed batch", async () => {
  const card = { ...draft, title: "示例知识", tags: ["示例"] } as RepoCard;
  vi.spyOn(api, "listFeatureFlags").mockResolvedValue({ flags: [] });
  vi.spyOn(api, "listTopicRepos").mockResolvedValue({ repos: [] });
  vi.spyOn(api, "listAllTaskKnowledge").mockResolvedValue(page([]));
  vi.spyOn(api, "getKnowledgeQualitySummary").mockResolvedValue({
    repos: [], totals: {}, generated_at: "2026-01-01",
  });
  const load = vi.spyOn(api, "listRepoCards").mockResolvedValue({ cards: [card] });
  const approve = vi.spyOn(api, "approveRepoCard").mockRejectedValueOnce(new Error("离线"))
    .mockResolvedValue(card);
  render(<TopicKnowledgeTab channels={channels} />);
  const select = await screen.findByLabelText("选择 示例知识") as HTMLInputElement;
  expect(screen.getAllByText("示例知识")).toHaveLength(2);
  fireEvent.click(select);
  fireEvent.click(screen.getByText("批量批准主题卡"));
  await screen.findByText("Error: 离线");
  expect(select.checked).toBe(true);
  expect(load).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByText("批量批准主题卡"));
  await waitFor(() => expect(load).toHaveBeenCalledTimes(4));
  expect(approve).toHaveBeenCalledWith("k");
  expect(select.checked).toBe(false);
});
