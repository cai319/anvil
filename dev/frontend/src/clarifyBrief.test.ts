import { describe, expect, it } from "vitest";
import {
  acceptableOpenQuestions,
  blockingOpenQuestions,
  draftQuestionGate,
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

describe("draft question gate", () => {
  it("derives blocking/ack gates from the textarea draft", () => {
    const withBlocker = draftQuestionGate(JSON.stringify({
      open_questions: ["[阻塞] 缺证据算完成吗？", "[已接受] 旧浏览器不覆盖"],
    }));
    expect(withBlocker.valid).toBe(true);
    expect(withBlocker.blocking).toEqual(["[阻塞] 缺证据算完成吗？"]);
    expect(withBlocker.acceptable).toEqual(["[已接受] 旧浏览器不覆盖"]);

    // 删除 [阻塞] 条目后，草稿门禁立即放行，无需先保存/重新拉取。
    const cleared = draftQuestionGate(JSON.stringify({
      open_questions: ["[已接受] 旧浏览器不覆盖"],
    }));
    expect(cleared.valid).toBe(true);
    expect(cleared.blocking).toEqual([]);
    expect(cleared.acceptable).toEqual(["[已接受] 旧浏览器不覆盖"]);
  });

  it("keeps confirm disabled for malformed or non-object drafts", () => {
    expect(draftQuestionGate("{不是 JSON}").valid).toBe(false);
    expect(draftQuestionGate("[]").valid).toBe(false);
    expect(draftQuestionGate("null").valid).toBe(false);
  });
});
