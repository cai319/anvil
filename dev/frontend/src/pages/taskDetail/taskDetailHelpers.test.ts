import { describe, expect, it } from "vitest";
import type { TimelineEvent } from "../../api/client";
import { parseClarifyQuestions } from "../../components/ClarifyQuestions";
import { parseDecisionCard } from "../../decisionCard";
import { describe as describeEvent } from "./taskDetailHelpers";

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
