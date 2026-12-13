import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  CLARIFY_LEDGER_UI_FLAG,
  clarifyLedgerUiEnabled,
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
});
