// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type Task } from "../../../app/api";
import { queries } from "../../../app/queries";
import { ApiError } from "../../../shared/api/errors";
import type { InboxItem } from "../api/inbox";
import { Inbox } from "./Inbox";

const dialogMocks = vi.hoisted(() => ({
  confirmDialog: vi.fn(),
  promptDialog: vi.fn(),
}));

vi.mock("../../../shared/ui/dialogs", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../shared/ui/dialogs")>();
  return { ...actual, ...dialogMocks };
});

function inboxItem(overrides: Partial<InboxItem> & Pick<InboxItem, "id" | "kind">): InboxItem {
  const { meta, ...rest } = overrides;
  return {
    title: "待处理事项",
    detail: "",
    task_id: "T-1",
    created_at: "2026-12-01T00:00:00Z",
    ...rest,
    meta: { ...meta },
  };
}

function timeoutError(): Error {
  const error = new Error("请求超时");
  error.name = "TimeoutError";
  return error;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const reviewItem = inboxItem({
  id: "review:T-1",
  kind: "review",
  title: "评审待通过",
  task_id: "T-1",
});

const revisionDraft = inboxItem({
  id: "draft:D-REV",
  kind: "draft",
  title: "工作流修订 — 拆分步骤",
  task_id: "T-1",
  meta: { draft_kind: "workflow_revision" },
});

function mockInbox(items: InboxItem[] = [reviewItem]) {
  vi.spyOn(queries, "inbox").mockResolvedValue({
    count: items.length, notice_count: 0, items,
  });
  vi.spyOn(queries, "roles").mockResolvedValue([]);
  vi.spyOn(api, "listLessons").mockResolvedValue([]);
}

describe("Inbox controller", () => {
  beforeEach(() => {
    dialogMocks.confirmDialog.mockReset();
    dialogMocks.promptDialog.mockReset();
    mockInbox();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("keeps a role-blocked draft disabled and shows every unresolved role in the detail", async () => {
    mockInbox([inboxItem({
      id: "draft:D1", kind: "draft", meta: { draft_kind: "tasks", role_suggestion_blockers: [{
        draft_id: "D2", status: "approved", apply_mode: "authorize", requested_assignees: ["pm", "qa"],
        reason: "authorization_not_consumed", missing_roles: ["pm"], unbound_roles: ["qa"], created_at: "",
      }] },
    })]);
    render(<Inbox />);
    const button = await screen.findByRole("button", { name: "先处理角色建议" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toBe("角色授权已批准，等待 planner 创建/绑定（未创建：pm；未绑定：qa）");
    fireEvent.click(screen.getByRole("button", { name: "展开" }));
    expect(screen.getByText(button.title)).toBeTruthy();
  });

  it("summarizes workflow decisions and sends approval to the exact editable proposal", async () => {
    mockInbox([inboxItem({
      id: "draft:D-1", kind: "draft", title: "工作流草案 — 提交报告",
      meta: { draft_kind: "workflow", quality_review_plan: [
        { mode: "delegated" }, { mode: "independent" }, { mode: "specialist" }, { mode: "specialist" },
      ] },
    })]);
    render(<Inbox />);
    const link = await screen.findByRole("link", { name: "评审并批准" });
    expect(link.getAttribute("href")).toBe("/tasks/T-1?tab=chat&draft=D-1");
    expect(screen.getByText("管理决策 1 · 专业核实 2 · 独立复核 1")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /批准/ })).toBeNull();
  });

  it("opens the exact decision without offering generic task approval", async () => {
    mockInbox([inboxItem({
      id: "quality_review:R1", kind: "quality_review", title: "决策与复核 · 核实导出记录",
      meta: { review_id: "R1" },
    })]);
    render(<Inbox />);
    const link = await screen.findByRole("link", { name: "处理决策与复核" });
    expect(link.getAttribute("href")).toBe("/tasks/T-1?tab=reviews&review=R1");
    expect(screen.queryByRole("button", { name: "通过" })).toBeNull();
  });

  it("shows an explicit loader error instead of an empty inbox, and retries", async () => {
    const inbox = vi.spyOn(queries, "inbox");
    inbox.mockRejectedValueOnce(new Error("inbox offline"));
    render(<Inbox />);

    expect(await screen.findByText(/inbox offline/)).toBeTruthy();
    expect(screen.queryByText(/没有待处理的事项/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("评审待通过")).toBeTruthy();
    expect(inbox).toHaveBeenCalledTimes(2);
  });

  it("aborts the inbox loader on unmount", async () => {
    const pending = deferred<{ count: number; notice_count: number; items: InboxItem[] }>();
    const inbox = vi.spyOn(queries, "inbox").mockReturnValue(pending.promise);
    const { unmount } = render(<Inbox />);
    await waitFor(() => expect(inbox).toHaveBeenCalled());
    const options = inbox.mock.calls[0][0] as { signal?: AbortSignal } | undefined;
    expect(options?.signal).toBeInstanceOf(AbortSignal);
    unmount();
    expect(options?.signal?.aborted).toBe(true);
  });

  it("surfaces a lesson loader failure instead of silently dropping lesson details", async () => {
    vi.spyOn(api, "listLessons").mockRejectedValue(new Error("lessons unavailable"));
    render(<Inbox />);
    expect(await screen.findByText(/lessons unavailable/)).toBeTruthy();
    // The inbox itself still renders; only the lesson projection failed.
    expect(await screen.findByText("评审待通过")).toBeTruthy();
  });

  it("prevents duplicate review submissions while the mutation is in flight", async () => {
    const pending = deferred<Task>();
    const review = vi.spyOn(api, "reviewTask").mockReturnValue(pending.promise);
    render(<Inbox />);
    expect(await screen.findByText("评审待通过")).toBeTruthy();

    const approve = screen.getByRole("button", { name: "通过" });
    fireEvent.click(approve);
    fireEvent.click(approve);
    expect(review).toHaveBeenCalledTimes(1);

    await act(async () => {
      pending.resolve({} as Task);
    });
    await waitFor(() => expect(queries.inbox).toHaveBeenCalledTimes(2));
  });

  it("maps an issue-board 409 to the board action link and refreshes", async () => {
    const inbox = vi.spyOn(queries, "inbox");
    vi.spyOn(api, "reviewTask").mockRejectedValue(
      new ApiError("409 Conflict: issue board is not ready", 409, "issue board is not ready"),
    );
    render(<Inbox />);
    expect(await screen.findByText("评审待通过")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "通过" }));
    expect(await screen.findByRole("link", { name: "打开问题板" })).toBeTruthy();
    expect(screen.getByText(/问题板尚未就绪/)).toBeTruthy();
    await waitFor(() => expect(inbox).toHaveBeenCalledTimes(2));
  });

  it("maps review-state 409 and generic 409 conflicts to refresh notices", async () => {
    const review = vi.spyOn(api, "reviewTask").mockRejectedValueOnce(
      new ApiError("409 Conflict: expected in_review", 409, "expected in_review"),
    );
    render(<Inbox />);
    expect(await screen.findByText("评审待通过")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "通过" }));
    expect(await screen.findByText(/已不在待评审状态/)).toBeTruthy();

    cleanup();
    mockInbox();
    review.mockRejectedValueOnce(
      new ApiError("409 Conflict: decision already answered", 409, "decision already answered"),
    );
    render(<Inbox />);
    expect(await screen.findByText("评审待通过")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "通过" }));
    expect(await screen.findByText(/状态冲突/)).toBeTruthy();
    expect(screen.getByText(/已刷新最新状态/)).toBeTruthy();
  });

  it("reports a timeout as an ambiguous outcome and refreshes", async () => {
    const inbox = vi.spyOn(queries, "inbox");
    vi.spyOn(api, "reviewTask").mockRejectedValue(timeoutError());
    render(<Inbox />);
    expect(await screen.findByText("评审待通过")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "通过" }));
    expect(await screen.findByText(/操作超时，结果未知/)).toBeTruthy();
    await waitFor(() => expect(inbox).toHaveBeenCalledTimes(2));
  });

  it("sends rework feedback when rejecting a task review", async () => {
    const review = vi.spyOn(api, "reviewTask").mockResolvedValue({} as Task);
    dialogMocks.promptDialog.mockResolvedValue("请补充复现证据");
    render(<Inbox />);
    expect(await screen.findByText("评审待通过")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "驳回" }));
    await waitFor(() => expect(review).toHaveBeenCalledWith(
      "T-1", false, { feedback: "请补充复现证据" },
    ));
    expect(dialogMocks.promptDialog).toHaveBeenCalledTimes(1);
  });

  it("renders deterministic context failure cards as read-only auto remediation", async () => {
    mockInbox([inboxItem({
      id: "step_failure:W1:V",
      kind: "blocker",
      title: "步骤 V 失败：agent_evidence missing",
      task_id: "T-1",
      meta: {
        todo_id: "todo-v",
        failure_class: "context_input_missing",
        workflow_id: "W1",
        step_id: "V",
        auto_remediation: {
          read_only: true,
          in_progress: true,
          round: 1,
          strategy: "evidence_remediation",
          target_slice_ids: ["A", "B"],
          kind: "evidence",
        },
        runtime_quota_incident: {
          runtime_id: "rt-1",
          failure_class: "quota_exhausted",
          workflow_id: "W1",
          step_id: "V",
        },
      },
    })]);
    render(<Inbox />);
    expect(await screen.findByText("自动补齐证据中（第 1 轮）")).toBeTruthy();
    expect(screen.getByText(/目标 Slice A、B/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "恢复运行时并重试" })).toBeNull();
    expect(screen.queryByRole("button", { name: "恢复运行时" })).toBeNull();
    expect(screen.queryByRole("button", { name: "关闭卡片" })).toBeNull();
    expect(screen.queryByText(/需要补充上游证据/)).toBeNull();
  });

  it("shows resume-and-retry on runtime quota cards and posts the retry target", async () => {
    const resume = vi.spyOn(api, "resumeRuntimeCircuit").mockResolvedValue({});
    mockInbox([inboxItem({
      id: "step_failure:W1:V",
      kind: "blocker",
      title: "步骤 V 失败：quota_exhausted",
      task_id: "T-1",
      meta: {
        todo_id: "todo-v",
        failure_class: "quota_exhausted",
        runtime_quota_incident: {
          runtime_id: "rt-1",
          failure_class: "quota_exhausted",
          workflow_id: "W1",
          step_id: "V",
        },
      },
    })]);
    render(<Inbox />);
    fireEvent.click(await screen.findByRole("button", { name: "恢复运行时并重试" }));
    await waitFor(() => expect(resume).toHaveBeenCalledWith("rt-1", {
      reason: "inbox_resume_and_retry",
      retry: { workflow_id: "W1", step_id: "V" },
    }));
  });

  it("does not offer resume-and-retry without an active runtime circuit", async () => {
    mockInbox([inboxItem({
      id: "step_failure:W1:V",
      kind: "blocker",
      title: "步骤 V 失败：quota_exhausted",
      task_id: "T-1",
      meta: {
        todo_id: "todo-v",
        failure_class: "quota_exhausted",
        runtime_id: "rt-1",
        workflow_id: "W1",
        step_id: "V",
      },
    })]);
    render(<Inbox />);
    expect(await screen.findByText(/步骤 V 失败/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "恢复运行时并重试" })).toBeNull();
    expect(screen.queryByRole("button", { name: "恢复运行时" })).toBeNull();
    expect(screen.queryByRole("button", { name: "关闭卡片" })).toBeNull();
  });

  it("offers only advertised recovery operations and confirms a skip", async () => {
    mockInbox([inboxItem({
      id: "step_failure:W1:cycle:loop:C1", kind: "blocker",
      meta: {
        todo_id: "todo-v", step_id: "S3.C1.decide", todo_updated_at: "stamp",
        recovery_options: ["retry_cycle", "skip_slice", "revise_with_cindy"],
      },
    })]);
    const recover = vi.spyOn(api, "recoverHumanTodo").mockRejectedValue(
      new ApiError("409", 409, { code: "recovery_unavailable", message: "当前步骤已结束" }),
    );
    dialogMocks.confirmDialog.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    render(<Inbox />);
    const skip = await screen.findByRole("button", { name: "跳过该 Slice" });
    expect(screen.getByText("步骤失败")).toBeTruthy();
    expect(screen.getByText("S3.C1.decide")).toBeTruthy();
    expect(screen.getByRole("button", { name: "重试整 Cycle" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "@Cindy 修订" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "关闭卡片" })).toBeNull();
    expect(screen.queryByRole("button", { name: "重试该 Slice" })).toBeNull();
    await act(async () => { fireEvent.click(skip); });
    expect(recover).not.toHaveBeenCalled();
    fireEvent.click(skip);
    expect(await screen.findByText("当前步骤已结束")).toBeTruthy();
    expect(recover).toHaveBeenCalledWith("todo-v", {
      option: "skip_slice", step_id: "S3.C1.decide", updated_at: "stamp",
    });
  });

  it("sends rework feedback when rejecting an editable workflow draft", async () => {
    mockInbox([revisionDraft]);
    const reject = vi.spyOn(api, "rejectDraftById").mockResolvedValue({});
    dialogMocks.promptDialog.mockResolvedValue("请拆分更细的步骤");
    render(<Inbox />);
    expect(await screen.findByText("拆分步骤")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "驳回" }));
    await waitFor(() => expect(reject).toHaveBeenCalledWith(
      "D-REV", "请拆分更细的步骤",
    ));
  });
});
