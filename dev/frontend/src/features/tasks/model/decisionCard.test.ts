import { describe, expect, it } from "vitest";

import {
  canAnswerDecision, decisionStateLabel, parseDecisionCard, stripLeadingMention,
} from "./decisionCard";

const block = (payload: unknown) =>
  "```anvil-questions\n" + JSON.stringify(payload) + "\n```";

const valid = {
  questions: [
    {
      id: "q1",
      text: "是否按 A 方案实现？",
      options: [
        { key: "A", text: "按 A 方案" },
        { key: "B", text: "按 B 方案" },
      ],
      recommend: "A",
      why: "改动更小",
    },
  ],
};

describe("parseDecisionCard", () => {
  it("parses a valid block into a question card", () => {
    const card = parseDecisionCard(`请确认\n\n${block(valid)}`, "D-1");
    expect(card.generic).toBe(false);
    expect(card.decisionId).toBe("D-1");
    expect(card.text).toBe("请确认");
    expect(card.questions).toHaveLength(1);
    expect(card.questions[0].recommend).toBe("A");
    expect(card.questions[0].options.map((o) => o.key)).toEqual(["A", "B"]);
  });

  it("returns a generic card when there is no block", () => {
    const card = parseDecisionCard("需要你决定是否继续", "D-2");
    expect(card.generic).toBe(true);
    expect(card.questions).toEqual([]);
    expect(card.text).toBe("需要你决定是否继续");
    expect(card.decisionId).toBe("D-2");
  });

  it("returns a generic card for a malformed or out-of-contract block", () => {
    for (const payload of [
      { questions: [] },
      { questions: [valid.questions[0], valid.questions[0],
        valid.questions[0], valid.questions[0]] },
      { questions: [{ text: "选？", options: [{ key: "A", text: "A" }], recommend: "A" }] },
      { questions: [{ text: "选？", options: [
        { key: "A", text: "A" }, { key: "B", text: "B" }, { key: "C", text: "C" },
        { key: "D", text: "D" }, { key: "E", text: "E" }], recommend: "A" }] },
    ]) {
      const card = parseDecisionCard(`正文\n\n${block(payload)}`, "D-3");
      expect(card.generic).toBe(true);
      expect(card.questions).toEqual([]);
      expect(card.text).toBe("正文");
    }
  });

  it("hides an unparsable block from the visible text", () => {
    const card = parseDecisionCard("正文\n```anvil-questions\n{oops}\n```", "D-4");
    expect(card.generic).toBe(true);
    expect(card.text).toBe("正文");
  });
});

describe("decision state mapping", () => {
  it("labels every decision state", () => {
    expect(decisionStateLabel("pending")).toBe("等待答复");
    expect(decisionStateLabel("answered")).toBe("已答复");
    expect(decisionStateLabel("superseded")).toBe("已被新请求取代");
    expect(decisionStateLabel("cancelled")).toBe("已取消");
    // 未知/缺失按 pending 处理，避免旧数据渲染成空白。
    expect(decisionStateLabel(undefined)).toBe("等待答复");
    expect(decisionStateLabel("weird")).toBe("等待答复");
  });

  it("only pending decisions are answerable", () => {
    expect(canAnswerDecision(undefined)).toBe(true);
    expect(canAnswerDecision("pending")).toBe(true);
    expect(canAnswerDecision("answered")).toBe(false);
    expect(canAnswerDecision("superseded")).toBe(false);
    expect(canAnswerDecision("cancelled")).toBe(false);
  });
});

describe("stripLeadingMention", () => {
  it("prefers the longer display name over a prefix slug", () => {
    expect(stripLeadingMention("@QA1 审核角色 请复核", ["qa1", "QA1 审核角色"]))
      .toBe("请复核");
  });

  it("strips the slug form and following punctuation", () => {
    expect(stripLeadingMention("@qa1，请复核", ["qa1", "QA1 审核角色"]))
      .toBe("请复核");
  });

  it("does not strip a mention without a word boundary", () => {
    expect(stripLeadingMention("@humanity 请保留", ["human"]))
      .toBe("@humanity 请保留");
  });

  it("leaves non-mention text untouched", () => {
    expect(stripLeadingMention("请复核", ["human"])).toBe("请复核");
  });
});
