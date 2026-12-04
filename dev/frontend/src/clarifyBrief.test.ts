import { describe, expect, it } from "vitest";
import {
  acceptableOpenQuestions,
  blockingOpenQuestions,
  openQuestionKind,
  splitOpenQuestions,
} from "./clarifyBrief";

describe("clarify open-question markers", () => {
  it("classifies blocking, accepted, and legacy entries", () => {
    expect(openQuestionKind("[阻塞] 证据不足时是否继续")).toBe("blocking");
    expect(openQuestionKind("  [已接受] 兼容旧格式")).toBe("accepted");
    expect(openQuestionKind("无前缀的旧条目")).toBe("legacy");
  });

  it("gives blocking precedence when both markers appear", () => {
    expect(openQuestionKind("[已接受][阻塞] 冲突标记")).toBe("blocking");
    expect(openQuestionKind("[阻塞][已接受] 冲突标记")).toBe("blocking");
  });

  it("splits a brief and only accepts non-blocking entries", () => {
    const brief = {
      open_questions: [
        "[阻塞] 缺证据算完成吗？",
        "[已接受] 旧浏览器不覆盖",
        "legacy 未标记",
      ],
    };
    const split = splitOpenQuestions(brief);
    expect(split.blocking).toEqual(["[阻塞] 缺证据算完成吗？"]);
    expect(split.accepted).toEqual(["[已接受] 旧浏览器不覆盖"]);
    expect(split.legacy).toEqual(["legacy 未标记"]);
    expect(blockingOpenQuestions(brief)).toHaveLength(1);
    expect(acceptableOpenQuestions(brief)).toEqual([
      "[已接受] 旧浏览器不覆盖",
      "legacy 未标记",
    ]);
  });
});
