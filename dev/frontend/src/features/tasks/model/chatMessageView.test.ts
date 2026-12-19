import { describe, expect, it } from "vitest";
import type { TimelineEvent } from "../../../app/api";
import { buildChatMessageView } from "./chatMessageView";

function event(overrides: Record<string, unknown>): TimelineEvent {
  return {
    key: "ev-1",
    kind: "mention",
    role: "cindy",
    ts: "2026-12-01T00:00:00Z",
    payload: {},
    ...overrides,
  } as unknown as TimelineEvent;
}

const nameFor = (slug: string) => slug;

describe("buildChatMessageView", () => {
  it("treats a human mention with a question block as a clarify card while clarifying", () => {
    const message = [
      "请确认\n",
      "```anvil-questions",
      JSON.stringify({ questions: [{ id: "q1", text: "范围？", dimension: "scope", blocking: true, options: [{ key: "A", text: "全部" }, { key: "B", text: "部分" }] }] }),
      "```",
    ].join("\n");
    const view = buildChatMessageView(
      event({ payload: { target: "human", message, clarify: true } }),
      { clarificationStatus: "in_progress", taskTerminal: false, nameFor },
    );
    expect(view.role).toBe("cindy");
    expect(view.hasQuestions).toBe(true);
    expect(view.showClarify).toBe(true);
    expect(view.showQuestions).toBe(false);
    expect(view.isSystemNote).toBe(false);
    expect(view.displayRole).toBe("cindy");
  });

  it("uses the backend reply_required flag instead of inferring from payload", () => {
    const view = buildChatMessageView(
      event({ payload: { target: "human", message: "@你 请看", reply_required: true } }),
      { clarificationStatus: "confirmed", taskTerminal: false, nameFor },
    );
    expect(view.replyRequired).toBe(true);
    expect(view.isHuman).toBe(false);
    expect(view.displayRole).toBe("cindy");
  });

  it("treats workflow pseudo-sender mentions as notifications only", () => {
    const view = buildChatMessageView(
      event({
        role: "workflow",
        execution_no: 1,
        step_id: "S2.startup-integration.verify",
        payload: {
          target: "human",
          message: "提交触发运行上限，需要人工确认",
          event: "run_cap_exceeded",
          reply_required: true,
          park_run: true,
        },
      }),
      { clarificationStatus: "confirmed", taskTerminal: false, nameFor },
    );
    expect(view.systemLabel).toBe("工作流引擎");
    expect(view.displayRole).toBe("工作流引擎");
    expect(view.replyRequired).toBe(false);
    expect(view.questionCard).toBe(false);
  });

  it("marks system notes without treating them as natural persons", () => {
    const view = buildChatMessageView(
      event({
        role: null,
        kind: "comment",
        payload: { body: "系统备注：审计完成", author: "system", for_step: "s1" },
      }),
      { clarificationStatus: "none", taskTerminal: false, nameFor },
    );
    expect(view.isSystemNote).toBe(true);
    expect(view.role).toBe("system");
    expect(view.displayRole).toBe("系统");
    expect(view.noteText).toBe("审计完成");
    expect(view.noteScope).toBe("s1");
  });

  it("hides the reply box once the task is terminal", () => {
    const view = buildChatMessageView(
      event({ payload: { target: "human", message: "请回复", reply_required: true } }),
      { clarificationStatus: "none", taskTerminal: true, nameFor },
    );
    expect(view.questionTerminal).toBe(true);
  });
});
