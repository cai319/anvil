// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, type FeatureFlag, type Reminder } from "../app/api";
import { queries } from "../app/queries";
import * as dialogs from "../shared/ui/dialogs";
import { Channels } from "./Channels";
import { Reminders } from "./Reminders";
import { Governance } from "./Governance";
import { FlagsTab } from "./tooling/FlagsTab";

vi.mock("../shared/live/useLiveRefresh", () => ({ useLiveRefresh: () => undefined }));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

it("shows mixed settings and sends only the selected bundle in one request", async () => {
  const flags: FeatureFlag[] = ["daily_review", "daily_review_activity_gate", "sandbox"].map((key, i) => ({
    key, value: i === 0, default: false, overridden: i === 0, title: key,
    category: "context", summary: "", description: "", config_attr: key,
  }));
  vi.spyOn(api, "listFeatureFlags").mockResolvedValue({ flags });
  const save = vi.spyOn(api, "setFeatureGroup").mockResolvedValue({
    flags: flags.map(f => ({ ...f, value: f.key !== "sandbox" })),
  });
  render(<FlagsTab />);
  const control = await screen.findByRole("checkbox", { name: "每日复盘" }) as HTMLInputElement;
  expect(control.indeterminate).toBe(true);
  fireEvent.click(control);
  expect(save).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledWith(["daily_review", "daily_review_activity_gate"], true);
  await waitFor(() => expect(control.checked).toBe(true));
  expect(control.indeterminate).toBe(false);
});

function setupGovernance(budget: Partial<Awaited<ReturnType<typeof api.getBudget>>> = {}) {
  vi.spyOn(queries, "freeze").mockResolvedValue({ frozen: false });
  vi.spyOn(queries, "tokens").mockResolvedValue({ input_tokens: 0, output_tokens: 0, total_tokens: 0, today_total_tokens: 0, by_role: [], by_day: [] });
  vi.spyOn(api, "getBudget").mockResolvedValue(budget as Awaited<ReturnType<typeof api.getBudget>>);
  vi.spyOn(api, "getSandboxStatus").mockResolvedValue({} as Awaited<ReturnType<typeof api.getSandboxStatus>>);
  vi.spyOn(api, "getReconcile").mockResolvedValue({ counts: { stale_workflows: 1 } } as Awaited<ReturnType<typeof api.getReconcile>>);
  vi.spyOn(api, "getHitlMetrics").mockResolvedValue({} as Awaited<ReturnType<typeof api.getHitlMetrics>>);
}

it("previews the communication preset and preserves the token budget until explicit save", async () => {
  window.history.replaceState(null, "", "/governance?tab=budget");
  setupGovernance({ communication_reserve: 0, daily_token_budget: 24000 });
  const save = vi.spyOn(api, "updateBudget").mockResolvedValue({});
  render(<Governance />);
  const preset = await screen.findByRole("button", { name: /6 执行.*2 通信/ });
  expect(screen.getByText(/弹性调度/)).toBeTruthy();
  fireEvent.click(preset);
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByText(/每个运行时最多 6 个.*全系统最多 7 个/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith({
    max_parallel_runtime: 8, max_parallel_system: 9, communication_reserve: 2, daily_token_budget: "24000",
  }));
});

it("keeps at least one execution slot in both pools and validates manual edits", async () => {
  window.history.replaceState(null, "", "/governance?tab=budget");
  setupGovernance({ communication_reserve: 1, max_parallel_runtime: 4, max_parallel_system: 3 });
  const save = vi.spyOn(api, "updateBudget").mockResolvedValue({});
  render(<Governance />);
  const reserve = await screen.findByLabelText("通信预留") as HTMLInputElement;
  const submit = screen.getByRole("button", { name: "保存" }) as HTMLButtonElement;
  expect(reserve.value).toBe("1");
  expect(reserve.max).toBe("2");
  for (const value of ["-1", "1.5", "3", ""]) {
    fireEvent.change(reserve, { target: { value } });
    expect(submit.disabled).toBe(true);
  }
  fireEvent.change(reserve, { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("运行时并发"), { target: { value: "1" } });
  expect(reserve.max).toBe("0");
  expect(submit.disabled).toBe(true);
  expect(save).not.toHaveBeenCalled();
  fireEvent.change(reserve, { target: { value: "0" } });
  fireEvent.click(submit);
  await waitFor(() => expect(save).toHaveBeenCalledWith({
    max_parallel_runtime: 1, max_parallel_system: 3, communication_reserve: 0, daily_token_budget: "",
  }));
});

it("preserves the budget contract on servers without communication reserves", async () => {
  window.history.replaceState(null, "", "/governance?tab=budget");
  setupGovernance({ max_parallel_runtime: 3, max_parallel_system: 5 });
  const save = vi.spyOn(api, "updateBudget").mockResolvedValue({});
  render(<Governance />);
  await screen.findByDisplayValue("5");
  expect(screen.queryByLabelText("通信预留")).toBeNull();
  expect(screen.queryByRole("button", { name: /6 执行/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith({
    max_parallel_runtime: 3, max_parallel_system: 5, daily_token_budget: "",
  }));
});

it("explains all reconciliation actions including disabled actions on focus", async () => {
  setupGovernance();
  render(<Governance />);
  fireEvent.click(screen.getByRole("button", { name: "运行态对账" }));
  const action = await screen.findByText("清理过期令牌");
  expect((action as HTMLButtonElement).disabled).toBe(true);
  const hints = document.querySelectorAll(".repair-items .hint-control");
  expect(hints.length).toBe(6);
  for (const hint of hints) {
    fireEvent.focus(hint);
    expect(screen.getByRole("tooltip").textContent).toBe(hint.getAttribute("aria-label"));
    fireEvent.blur(hint);
  }
});

it("defers audit data until the audit area is opened", async () => {
  setupGovernance();
  const read = vi.spyOn(api, "listAudit").mockResolvedValue([]);
  render(<Governance />);
  expect(read).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "审计日志" }));
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
});

it("distinguishes one-shot conditions from recurring schedules and hides legacy history", async () => {
  vi.spyOn(queries, "roles").mockResolvedValue([]);
  const common = { role_slug: "dev", next_fire_at: "2026-12-23T00:00:00Z" };
  vi.spyOn(api, "listReminders").mockResolvedValue([
    { ...common, id: "r1", kind: "when", when_condition: "task:T-7:done", status: "pending", prompt: "收割" } as Reminder,
    { role_slug: "dev", id: "r3", kind: "cron", status: "pending", prompt: "每日" } as Reminder,
    { ...common, id: "r2", kind: "at", status: "fired", prompt: "维护历史" } as Reminder,
  ]);
  render(<Reminders />);
  await screen.findByText(/等待任务 T-7/);
  expect(screen.queryByText("维护历史")).toBeNull();
  expect(screen.queryByText(/2026-12/)).toBeNull();
  expect(screen.getByText("循环")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("重复方式"), { target: { value: "once" } });
  expect(screen.getByText("一次性")).toBeTruthy();
  expect(screen.queryByText("循环")).toBeNull();
  expect(screen.queryByText(/2026-12/)).toBeNull();
});

it("keeps reminder bodies collapsed and searchable, including hidden conditions", async () => {
  vi.spyOn(queries, "roles").mockResolvedValue([]);
  const prompt = "每天复盘".repeat(100);
  vi.spyOn(api, "listReminders").mockResolvedValue([
    { id: "rem1", role_slug: "dev", status: "pending", kind: "when", when_condition: "T-7", prompt } as Reminder,
  ]);
  render(<Reminders />);
  const card = (await screen.findByText(prompt)).closest("details")!;
  expect(card.open).toBe(false);
  fireEvent.click(card.querySelector("summary")!);
  expect(card.open).toBe(true);
  const search = screen.getByLabelText("搜索提醒");
  fireEvent.change(search, { target: { value: "T-9" } });
  expect(screen.queryByText(prompt)).toBeNull();
  fireEvent.change(search, { target: { value: "T-7" } });
  expect(screen.getByText(prompt)).toBeTruthy();
});

it("skips a deleted channel and keeps knowledge tools closed until requested", async () => {
  window.history.replaceState(null, "", "/channels?channel=deleted&tab=knowledge");
  vi.spyOn(queries, "channels").mockResolvedValue([{ id: "live", name: "测试频道" }] as Awaited<ReturnType<typeof queries.channels>>);
  vi.spyOn(queries, "roles").mockResolvedValue([]);
  vi.spyOn(queries, "tasks").mockResolvedValue([]);
  const read = vi.spyOn(api, "listParticipants").mockResolvedValue([]);
  vi.spyOn(api, "listWorkspaceKnowledge").mockResolvedValue([]);
  vi.spyOn(api, "reviewWorkspaceKnowledge").mockResolvedValue({ total: 0 } as Awaited<ReturnType<typeof api.reviewWorkspaceKnowledge>>);
  render(<Channels />);
  await screen.findByText("找不到此频道，请重新选择。");
  expect(read).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("测试频道"));
  const toggle = await screen.findByRole("button", { name: /创建或收割知识/ });
  expect(read).toHaveBeenCalledWith("live");
  expect(screen.getByText("新增知识卡").closest("section")?.hidden).toBe(true);
  expect(screen.getByText("从任务收割").closest("section")?.hidden).toBe(true);
  expect(screen.getByText("知识复盘").closest("[hidden]")).toBeNull();
  fireEvent.click(toggle);
  expect(screen.getByText("从任务收割").closest("section")?.hidden).toBe(false);

  vi.spyOn(dialogs, "confirmDialog").mockResolvedValue(true);
  vi.spyOn(api, "deleteChannel").mockResolvedValue(undefined);
  vi.mocked(queries.channels).mockResolvedValue([]);
  fireEvent.click(screen.getByText("设置"));
  fireEvent.click(screen.getByText("删除频道"));
  await waitFor(() => expect(screen.queryByText("测试频道")).toBeNull());
  expect(read).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("找不到此频道，请重新选择。")).toBeNull();
});
