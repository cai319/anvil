// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TimelineEvent } from "../../../../app/api";
import { formatDateTime } from "../../../../shared/ui/time";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";
import { ChatMessageItem } from "./ChatMessageItem";

function fakeModel(): TaskDetailModel {
  return {
    id: "T1",
    task: { id: "T1", status: "in_progress" },
    clarification: { task_id: "T1", status: "none" },
    roles: [],
    decisionsById: {},
    roleLiveFor: () => null,
    timeline: [],
    refresh: vi.fn(),
    answerDecision: vi.fn(),
  } as unknown as TaskDetailModel;
}

describe("ChatMessageItem", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  function mention(id: number, role: string, payload: Record<string, unknown>): TimelineEvent {
    return { key: "activity-" + id, ts: "2026-12-19T00:38:59Z", role, kind: "mention",
      payload: { target: "human", message: "请确认", reply_required: true, ...payload },
    } as unknown as TimelineEvent;
  }

  function renderPrompt(first: TimelineEvent, ...rest: TimelineEvent[]) {
    const model = fakeModel();
    model.timeline = [first, ...rest];
    render(<ChatMessageItem model={model} ev={first}
      roleTokens={new Map()} displayNameFor={slug => slug} />);
    return screen.queryByPlaceholderText(/直接回复/);
  }

  it.each(["qa", "dev"])("does not close another request when human answers %s", (target) => {
    const first = mention(1, "dev", { request_id: "R1", mention_state: "live" });
    const second = mention(2, target, { request_id: "R2", mention_state: "live" });
    const reply = mention(3, "human", { target, request_id: "R2", reply_to: "2" });
    expect(renderPrompt(first, second, reply)).toBeTruthy();
  });

  it("hides an exact reply even if its original row predates the delta", () => {
    expect(renderPrompt(mention(1, "dev", { request_id: "R1", mention_state: "live" }),
      mention(3, "human", { target: "dev", request_id: "R1" }))).toBeNull();
  });

  it.each(["answered", "suppressed", "superseded"])("honors a %s lifecycle without later events", state => {
    expect(renderPrompt(mention(1, "dev", { mention_state: state }))).toBeNull();
  });

  it("does not guess when a reply lacks a request id", () => {
    expect(renderPrompt(mention(1, "dev", { request_id: "R1", mention_state: "live" }),
      mention(3, "human", { target: "dev" }))).toBeTruthy();
  });

  it.each([[1, false], ["2", true], [undefined, false]])("matches legacy thread parent %s precisely", (reply_to, visible) => {
    expect(Boolean(renderPrompt(mention(1, "dev", {}),
      mention(3, "human", { target: "dev", reply_to })))).toBe(visible);
  });

  it.each([
    ["dev", "核对完成。\n【技术细节】\n编号 123\n【/技术细节】", true],
    ["human", "核对完成。\n【技术细节】\n编号 123\n【/技术细节】", false],
    ["dev", "核对完成。\n【技术细节】\n编号 123\n【/技术细节】\n请确认", false],
  ])("only folds a final agent appendix for %s", (role, body, folded) => {
    const ev = { key: "comment-1", kind: "comment", role, payload: { body } } as unknown as TimelineEvent;
    const { container } = render(<ChatMessageItem model={fakeModel()} ev={ev}
      roleTokens={new Map()} displayNameFor={slug => slug} />);
    expect(container.textContent).toContain("编号 123");
    expect(Boolean(container.querySelector(".thread-appendix:not([open])"))).toBe(folded);
  });

  it("shows the full date and time for chat messages", () => {
    const ts = "2026-12-18T16:30:45+00:00";
    const event = {
      key: "activity-1",
      ts,
      kind: "comment",
      role: "human",
      payload: { body: "hello" },
    } as unknown as TimelineEvent;
    render(
      <ChatMessageItem
        model={fakeModel()}
        ev={event}
        roleTokens={new Map()}
        displayNameFor={(slug) => slug}
      />,
    );
    expect(screen.getByText(formatDateTime(ts))).toBeTruthy();
    expect(screen.getByText(formatDateTime(ts)).textContent)
      .toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  });

  it("renders a workflow pseudo-sender mention as a notification, not a reply card", () => {
    const event = {
      key: "activity-9",
      ts: "2026-12-19T00:38:59+00:00",
      kind: "mention",
      role: "workflow",
      execution_no: 1,
      step_id: "S2.startup-integration.verify",
      payload: {
        target: "human",
        message: "任务提交触发运行上限，需要人工确认。",
        event: "run_cap_exceeded",
        reply_required: true,
        park_run: true,
      },
    } as unknown as TimelineEvent;
    const { container } = render(
      <ChatMessageItem
        model={fakeModel()}
        ev={event}
        roleTokens={new Map()}
        displayNameFor={(slug) => (slug === "human" ? "你（自然人）" : slug)}
      />,
    );
    const item = container.querySelector(".thread-item");
    expect(item?.classList.contains("is-system-event")).toBe(true);
    expect(item?.classList.contains("is-mention")).toBe(false);
    expect(container.querySelector(".mention-avatar")).toBeNull();
    expect(screen.getByText("工作流引擎")).toBeTruthy();
    expect(screen.getByText("仅通知")).toBeTruthy();
    expect(screen.queryByText("发给")).toBeNull();
    expect(screen.queryByText("@你（自然人）")).toBeNull();
    expect(screen.queryByPlaceholderText(/直接回复/)).toBeNull();
  });
});
