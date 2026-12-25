import { describe, expect, it } from "vitest";
import type { TimelineEvent } from "../../../../app/api";
import { parseClarifyQuestions } from "../ClarifyQuestions";
import { parseDecisionCard } from "../../model/decisionCard";
import {
  describe as describeEvent, humanizeGovernanceReason, mentionChips,
  parseSystemNotice,
} from "./taskDetailHelpers";

const DISPLAY_NAMES: Record<string, string> = {
  cindy: "Cindy",
  dev: "开发",
  human: "你（自然人）",
  qa: "质检",
};
const nameFor = (slug: string) => DISPLAY_NAMES[slug] ?? slug;

const QUESTIONS = {
  questions: [{
    id: "q1",
    text: "是否继续？",
    options: [
      { key: "A", text: "继续" },
      { key: "B", text: "停下" },
    ],
    recommend: "A",
    why: "范围已经明确",
  }],
};

const QUESTION_BLOCK = "```anvil-questions\n"
  + JSON.stringify(QUESTIONS)
  + "\n```";

function mention(message: string): TimelineEvent {
  return {
    kind: "mention",
    role: "cindy",
    payload: { target: "human", message },
  } as unknown as TimelineEvent;
}

describe("parseSystemNotice", () => {
  const BLOCKED = "[委派被治理阻塞] 子任务 b2f37b3f-3b7a-4c81-8165-72df960e624a"
    + "《S2 契约增量修订 v1.1》已阻塞约 120 秒，父步骤 S5 正在等待。"
    + "原因：web-game-designer: role web-game-designer concurrency limit 2 reached。"
    + "请检查并发/预算/冻结闸门，必要时调整任务优先级。";

  it("structures a governance-blocked delegation notice", () => {
    const notice = parseSystemNotice(BLOCKED);
    expect(notice).toMatchObject({
      kind: "delegation_blocked",
      tag: "委派被治理阻塞",
      childTaskId: "b2f37b3f-3b7a-4c81-8165-72df960e624a",
      childTitle: "S2 契约增量修订 v1.1",
      parentStep: "S5",
      blockedSeconds: 120,
    });
    if (notice?.kind !== "delegation_blocked") throw new Error("unexpected notice");
    expect(notice.reason).toBe("角色 web-game-designer 的并发已达上限（2）");
    expect(notice.rawReason).toContain("concurrency limit 2 reached");
    expect(notice.advice).toContain("调整任务优先级");
  });

  it("falls back to a tagged notice for unknown system text", () => {
    expect(parseSystemNotice("[预算冻结] 本月 token 已用完。")).toEqual({
      kind: "tagged", tag: "预算冻结", body: "本月 token 已用完。",
    });
    expect(parseSystemNotice("普通系统事件")).toBeNull();
  });
});

describe("humanizeGovernanceReason", () => {
  it("translates known governance limits and keeps unknown reasons raw", () => {
    expect(humanizeGovernanceReason("system concurrency limit 4 reached"))
      .toBe("系统并发已达上限（4）");
    expect(humanizeGovernanceReason("runtime rt-1 concurrency limit 1 reached"))
      .toBe("运行时 rt-1 的并发已达上限（1）");
    expect(humanizeGovernanceReason("workspace frozen"))
      .toBe("workspace frozen");
  });
});

describe("describe mention", () => {
  it("keeps anvil-questions for clarify and decision cards to parse", () => {
    const view = describeEvent(mention(`请确认\n\n${QUESTION_BLOCK}`));

    expect(view.text).toContain("```anvil-questions");
    expect(parseClarifyQuestions(view.text).questions).toHaveLength(1);

    const card = parseDecisionCard(view.text, "D-1");
    expect(card.generic).toBe(false);
    expect(card.questions[0].options.map((option) => option.key)).toEqual(["A", "B"]);
    expect(card.text).not.toContain("anvil-questions");
  });

  it("exposes the reply-required semantics for @human notifications", () => {
    const view = describeEvent({
      kind: "mention",
      role: "pm",
      payload: {
        target: "human",
        message: "进度：已完成第一步",
        reply_required: false,
        park_run: false,
      },
    } as unknown as TimelineEvent);
    expect(view.replyRequired).toBe(false);
    expect(view.parkRun).toBe(false);
  });

  it("exposes the invalid-question diagnostic from the resolved payload", () => {
    const view = describeEvent({
      kind: "mention",
      role: "pm",
      payload: {
        target: "human",
        message: "请确认\n\n```anvil-questions\n{\"questions\": []}\n```",
        reply_required: true,
        park_run: true,
        invalid_question: "anvil-questions has no renderable questions",
      },
    } as unknown as TimelineEvent);
    expect(view.replyRequired).toBe(true);
    expect(view.parkRun).toBe(true);
    expect(view.invalidQuestion).toBe(
      "anvil-questions has no renderable questions");
  });

  it("exposes the backend-resolved lifecycle state for @human mentions", () => {
    const answered = describeEvent({
      kind: "mention",
      role: "pm",
      payload: {
        target: "human",
        message: "请确认规则",
        mention_state: "answered",
        mention_reason: "human_comment",
      },
    } as unknown as TimelineEvent);
    expect(answered.mentionState).toBe("answered");
    expect(answered.mentionReason).toBe("human_comment");

    const live = describeEvent({
      kind: "mention",
      role: "pm",
      payload: {
        target: "human",
        message: "这条还没人回",
        mention_state: "live",
        mention_reason: null,
      },
    } as unknown as TimelineEvent);
    expect(live.mentionState).toBe("live");
    expect(live.mentionReason).toBeNull();

    // 缺失时保持 undefined，前端不自行推断。
    const legacy = describeEvent(mention("普通提醒"));
    expect(legacy.mentionState).toBeUndefined();
    expect(legacy.mentionReason).toBeUndefined();
  });

  it("still strips internal markers from ordinary comment bodies", () => {
    const view = describeEvent({
      kind: "comment",
      role: "cindy",
      payload: {
        body: "正文\n```anvil-slice-criteria\n{\"entry\":[]}\n```",
      },
    } as unknown as TimelineEvent);
    expect(view.text).toBe("正文");
  });
});

describe("multi-recipient mention card", () => {
  const multi = (payload: Record<string, unknown>) => describeEvent({
    kind: "mention",
    role: "pm",
    payload,
  } as unknown as TimelineEvent);

  it("renders one card with a chip per recipient and the body once", () => {
    const view = multi({
      target: "qa",
      recipients: ["qa", "dev", "cindy"],
      message: "请会签",
      delivery_states: { qa: "woken", dev: "undeliverable", cindy: "read" },
    });

    expect(view.recipients).toEqual(["qa", "dev", "cindy"]);
    expect(view.text.split("请会签")).toHaveLength(2); // body rendered once

    const chips = mentionChips(view, nameFor);
    expect(chips.map((chip) => chip.label)).toEqual(["质检", "开发", "Cindy"]);
    expect(chips.map((chip) => chip.undelivered))
      .toEqual([false, true, false]);
  });

  it("does not repeat the leading @ list that the server already stripped", () => {
    const view = multi({
      target: "qa",
      recipients: ["qa", "dev"],
      message: "请会签",
    });

    expect(view.text).toBe("请会签");
    expect(view.text).not.toContain("@qa");
    expect(view.text).not.toContain("@dev");
  });

  it("falls back to the legacy single target when recipients are absent", () => {
    const view = describeEvent(mention("@human 进度：已完成第一步"));

    expect(view.recipients).toEqual(["human"]);
    expect(view.text).toBe("进度：已完成第一步");
    expect(mentionChips(view, nameFor)).toEqual([
      { slug: "human", label: "你（自然人）", undelivered: false },
    ]);
  });

  it("keeps a legacy target mention's rendering unchanged", () => {
    const view = describeEvent(mention("@human 进度：已完成第一步"), nameFor);

    expect(view.mention).toBe("human"); // payload target, not the sender
    expect(view.recipients).toEqual(["human"]);
    expect(view.text).toBe("进度：已完成第一步");
    expect(mentionChips(view, nameFor)).toEqual([
      { slug: "human", label: "你（自然人）", undelivered: false },
    ]);
  });
});

describe("thread reply marker", () => {
  const reply = (payload: Record<string, unknown>) => describeEvent({
    kind: "mention",
    role: "qa",
    payload,
  } as unknown as TimelineEvent);

  it("exposes thread_id and reply_to for a threaded reply", () => {
    const view = reply({
      target: "pm",
      message: "收到",
      thread_id: "41",
      reply_to: "41",
    });

    expect(view.threadId).toBe("41");
    expect(view.replyTo).toBe("41");
  });

  it("resolves a legacy numeric reply_to without thread_id", () => {
    const view = reply({ target: "pm", message: "旧回复", reply_to: "17" });

    expect(view.threadId).toBeUndefined();
    expect(view.replyTo).toBe("17");
  });

  it("does not mistake a decision-id reply_to for a thread", () => {
    const view = reply({
      target: "qa",
      message: "答复决策",
      reply_to: "dec-0f6c3a3e-2ba7-4f23-9b11-2f2d2b0f6d5e",
    });

    expect(view.replyTo).toBeUndefined();
  });

  it("exposes the reply request id for an exact answer", () => {
    const view = reply({
      target: "human",
      message: "请确认",
      reply_required: true,
      request_id: "req-123",
    });

    expect(view.requestId).toBe("req-123");
  });
});

describe("自动恢复通知", () => {
  it("旧记录显示重试次数，不显示不存在的运行状态", () => {
    const ev = { kind: "run", payload: { recovered_run_id: "r1", attempt: 2 } } as unknown as TimelineEvent;
    expect(describeEvent(ev)).toEqual({ text: "上次运行失败，已安排第 2 次自动恢复。" });
    const message = "已安排自动恢复。";
    expect(describeEvent({ ...ev, payload: { ...ev.payload, message } })).toEqual({ text: message });
  });
});
