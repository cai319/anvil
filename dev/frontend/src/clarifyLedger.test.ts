import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  CLARIFY_LEDGER_UI_FLAG,
  acceptanceLabel,
  chosenLabel,
  clarifyLedgerUiEnabled,
  coverageWarningLabel,
  recommendedLabel,
  type ClarificationLedger,
} from "./clarifyLedger";
import { ClarificationLedgerPanel } from "./components/ClarificationLedgerSummary";

const LEDGER: ClarificationLedger = {
  task_id: "T1",
  summary: {
    rounds: 1,
    recorded_rounds: 1,
    questions: 1,
    has_records: true,
    max_rounds: 10,
  },
  rounds: [
    {
      round: 1,
      run_id: "run-1",
      source_activity_id: 7,
      format_valid: true,
      diagnostic: null,
      created_at: "2026-12-13T00:00:00+00:00",
      questions: [
        {
          question_id: "scope",
          ordinal: 1,
          text: "范围？",
          options: [
            { key: "A", text: "甲" },
            { key: "B", text: "乙" },
          ],
          recommended: "A",
          why: "先定边界",
        },
      ],
    },
  ],
  truncated: false,
};

function render(flags: ReadonlyArray<{ key: string; value: boolean }> | null,
                ledger: ClarificationLedger | null): string {
  return renderToStaticMarkup(
    createElement(ClarificationLedgerPanel, { flags, ledger }));
}

describe("clarifyLedgerUiEnabled", () => {
  it("defaults off and only enables on the explicit true flag", () => {
    expect(clarifyLedgerUiEnabled(undefined)).toBe(false);
    expect(clarifyLedgerUiEnabled([])).toBe(false);
    expect(clarifyLedgerUiEnabled([
      { key: CLARIFY_LEDGER_UI_FLAG, value: false },
    ])).toBe(false);
    expect(clarifyLedgerUiEnabled([
      { key: CLARIFY_LEDGER_UI_FLAG, value: true },
    ])).toBe(true);
  });
});

describe("recommendedLabel", () => {
  it("shows the option text and falls back to the raw key", () => {
    expect(recommendedLabel(LEDGER.rounds[0].questions[0])).toBe("A. 甲");
    expect(recommendedLabel({
      ...LEDGER.rounds[0].questions[0],
      recommended: "Z",
    })).toBe("Z");
    expect(recommendedLabel({
      ...LEDGER.rounds[0].questions[0],
      recommended: null,
    })).toBe("");
  });
});

const ANSWERED: ClarificationLedger = {
  ...LEDGER,
  summary: {
    ...LEDGER.summary,
    answered: 1,
    unanswered: 0,
    unlinked: 0,
    recommended_questions: 1,
    recommendations_answered: 1,
    recommendations_accepted: 0,
  },
  rounds: [
    {
      ...LEDGER.rounds[0],
      questions: [
        {
          ...LEDGER.rounds[0].questions[0],
          answer: {
            question_id: "scope",
            chosen_option: "B",
            free_text: null,
            accepted_recommendation: false,
            unlinked: false,
            source_activity_id: 9,
            created_at: "2026-12-13T00:00:00+00:00",
          },
        },
        {
          question_id: "stack",
          ordinal: 2,
          text: "技术栈？",
          options: [{ key: "C", text: "丙" }],
          recommended: "C",
          why: null,
          answer: null,
        },
      ],
    },
  ],
};

const UNLINKED: ClarificationLedger = {
  ...LEDGER,
  summary: {
    ...LEDGER.summary,
    answered: 0,
    unanswered: 1,
    unlinked: 1,
  },
  rounds: [
    {
      ...LEDGER.rounds[0],
      unlinked_answers: [
        {
          question_id: null,
          chosen_option: null,
          free_text: "直接说：用 PostgreSQL",
          accepted_recommendation: null,
          unlinked: true,
          source_activity_id: 9,
          created_at: "2026-12-13T00:00:00+00:00",
        },
      ],
    },
  ],
};

describe("chosenLabel / acceptanceLabel", () => {
  it("labels the chosen option and acceptance", () => {
    const [answered] = ANSWERED.rounds[0].questions;
    expect(chosenLabel(answered)).toBe("B. 乙");
    expect(acceptanceLabel(answered)).toBe("未采纳推荐");
    expect(acceptanceLabel({
      ...answered,
      answer: { ...answered.answer, accepted_recommendation: true },
    })).toBe("已采纳推荐");
  });

  it("is empty for unanswered or unlinked answers", () => {
    expect(chosenLabel(LEDGER.rounds[0].questions[0])).toBe("");
    expect(acceptanceLabel(LEDGER.rounds[0].questions[0])).toBe("");
    expect(chosenLabel({
      ...ANSWERED.rounds[0].questions[0],
      answer: {
        ...ANSWERED.rounds[0].questions[0].answer!,
        unlinked: true,
      },
    })).toBe("");
  });
});

describe("ClarificationLedgerPanel", () => {
  it("renders nothing when the UI switch is off", () => {
    expect(render([{ key: CLARIFY_LEDGER_UI_FLAG, value: false }], LEDGER))
      .toBe("");
  });

  it("renders nothing when the task has no recorded rounds", () => {
    expect(render([{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], {
      ...LEDGER,
      summary: { ...LEDGER.summary, rounds: 0, questions: 0, has_records: false },
      rounds: [],
    })).toBe("");
  });

  it("shows the round count, questions, options and recommendation", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], LEDGER);
    expect(html).toContain("澄清记录");
    expect(html).toContain("共 1 轮");
    expect(html).toContain("第 1 轮");
    expect(html).toContain("范围？");
    expect(html).toContain("A. 甲");
    expect(html).toContain("B. 乙");
    expect(html).toContain("推荐：A. 甲");
    expect(html).toContain("先定边界");
  });

  it("shows answered/unanswered counts and recommendation acceptance", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], ANSWERED);
    expect(html).toContain("已回答 1 / 未回答 0");
    expect(html).toContain("推荐采纳：0/1");
    expect(html).toContain("已选：B. 乙");
    expect(html).toContain("未采纳推荐");
    // 第二题未点选：保持未回答，绝不显示成默认接受推荐。
    expect(html).toContain("技术栈？");
    expect(html).toContain("未回答");
    expect(html).not.toContain("已选：C");
  });

  it("shows unlinked free-text answers separately", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], UNLINKED);
    expect(html).toContain("未关联回答：1");
    expect(html).toContain("未关联补充：");
    expect(html).toContain("直接说：用 PostgreSQL");
  });
});

const STRICT_WARNING: ClarificationLedger = {
  ...LEDGER,
  summary: {
    ...LEDGER.summary,
    covered_dimensions: ["goal"],
    coverage_warnings: ["constraints", "risks"],
  },
};

describe("coverageWarningLabel", () => {
  it("maps the fixed vocabulary to Chinese labels", () => {
    expect(coverageWarningLabel("constraints")).toBe("约束");
    expect(coverageWarningLabel("risks")).toBe("风险");
    expect(coverageWarningLabel("acceptance")).toBe("验收");
    expect(coverageWarningLabel("mystery")).toBe("mystery");
  });
});

describe("ClarificationLedgerPanel coverage warnings", () => {
  it("shows one non-blocking warning per missing dimension", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], STRICT_WARNING);
    expect(html).toContain("未覆盖：约束");
    expect(html).toContain("未覆盖：风险");
    expect(html).toContain("不阻塞确认");
    // 不生成任何会阻止确认的交互。
    expect(html).not.toContain("button");
  });

  it("shows no coverage warning when the summary has none", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], LEDGER);
    expect(html).not.toContain("未覆盖");
  });

  it("shows no coverage warning when the UI switch is off", () => {
    expect(render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: false }], STRICT_WARNING))
      .toBe("");
  });
});
