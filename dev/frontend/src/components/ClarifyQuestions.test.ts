import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  ClarifyQuestions,
  parseClarifyQuestions,
} from "./ClarifyQuestions";

const BLOCK = "请回答\n\n```anvil-questions\n"
  + JSON.stringify({
    questions: [
      {
        id: "q1",
        text: "证据不足时算完成吗？",
        dimension: "acceptance",
        blocking: true,
        options: [
          { key: "A", text: "算" },
          { key: "B", text: "不算" },
        ],
        recommend: "B",
        why: "验收需要可观察证据",
      },
      {
        id: "q2",
        text: "是否覆盖旧浏览器？",
        dimension: "non_goals",
        blocking: false,
        options: [
          { key: "A", text: "覆盖" },
          { key: "B", text: "不覆盖" },
        ],
        recommend: "B",
      },
    ],
  })
  + "\n```";

describe("ClarifyQuestions lifecycle display", () => {
  it("preserves dimension and blocking when parsing the block", () => {
    const parsed = parseClarifyQuestions(BLOCK);
    expect(parsed.questions).toHaveLength(2);
    expect(parsed.questions[0].dimension).toBe("acceptance");
    expect(parsed.questions[0].blocking).toBe(true);
    expect(parsed.questions[1].dimension).toBe("non_goals");
    expect(parsed.questions[1].blocking).toBe(false);
  });

  it("shows dimension and blocking/awaiting-acceptance labels on the card", () => {
    const parsed = parseClarifyQuestions(BLOCK);
    const html = renderToStaticMarkup(createElement(ClarifyQuestions, {
      taskId: "T-1",
      target: "cindy",
      questions: parsed.questions,
      clarifyStatus: "in_progress",
      mode: "clarify",
      onAnswered: () => {},
    }));
    expect(html).toContain("验收");
    expect(html).toContain("非目标");
    expect(html).toContain("阻塞");
    expect(html).toContain("待接受");
    expect(html).toContain("推荐");
  });
});
