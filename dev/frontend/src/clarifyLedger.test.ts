import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  CLARIFY_LEDGER_UI_FLAG,
  acceptanceLabel,
  briefChangeTypeLabel,
  briefFieldLabel,
  briefValueText,
  chosenLabel,
  clarifyLedgerUiEnabled,
  confirmBlockedByScopeAck,
  coverageWarningLabel,
  formatAcceptanceRate,
  isSensitiveBriefField,
  resolveQuestionIds,
  scopeAckRequired,
  visibleCoverageWarnings,
  recommendedLabel,
  type ClarificationLedger,
} from "./clarifyLedger";
import {
  ClarificationLedgerPanel,
  CoverageWarningNotice,
  ScopeImpactAck,
} from "./components/ClarificationLedgerSummary";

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

describe("CoverageWarningNotice", () => {
  function renderNotice(warnings: string[]): string {
    return renderToStaticMarkup(
      createElement(CoverageWarningNotice, { warnings }));
  }

  it("shows strict warnings without the ledger UI switch", () => {
    const warnings = visibleCoverageWarnings(STRICT_WARNING.summary);
    const html = renderNotice(warnings);
    expect(html).toContain("未覆盖：约束");
    expect(html).toContain("未覆盖：风险");
    expect(html).toContain("不阻塞确认");
    // 纯提示：没有会阻塞确认的交互。
    expect(html).not.toContain("button");
  });

  it("renders nothing when no dimension is uncovered", () => {
    expect(visibleCoverageWarnings(LEDGER.summary)).toEqual([]);
    expect(renderNotice([])).toBe("");
  });
});

const WITH_BRIEF_CHANGES: ClarificationLedger = {
  ...LEDGER,
  summary: {
    ...LEDGER.summary,
    brief_changes: 3,
    assumption_changes: 1,
    risk_changes: 1,
  },
  rounds: [
    {
      ...LEDGER.rounds[0],
      brief_changes: [
        {
          field: "assumptions",
          change_type: "changed",
          old_value: ["已有用户表"],
          new_value: ["已有用户表", "支持 SSO"],
          from_version: 1,
          to_version: 2,
        },
        {
          field: "risks",
          change_type: "removed",
          old_value: ["会话固定"],
          new_value: [],
          from_version: 1,
          to_version: 2,
        },
      ],
    },
  ],
  unattached_brief_changes: [
    {
      field: "goal",
      change_type: "added",
      old_value: null,
      new_value: "实现登录",
      from_version: 0,
      to_version: 1,
    },
  ],
};

describe("brief delta labels", () => {
  it("labels known fields and falls back to the raw field name", () => {
    expect(briefFieldLabel("assumptions")).toBe("假设");
    expect(briefFieldLabel("risks")).toBe("风险");
    expect(briefFieldLabel("mystery")).toBe("mystery");
  });

  it("flags assumptions and risks for special visibility", () => {
    expect(isSensitiveBriefField("assumptions")).toBe(true);
    expect(isSensitiveBriefField("risks")).toBe(true);
    expect(isSensitiveBriefField("goal")).toBe(false);
  });

  it("labels change types and renders old/new values", () => {
    const change = WITH_BRIEF_CHANGES.rounds[0].brief_changes![0];
    expect(briefChangeTypeLabel(change)).toBe("修改");
    expect(briefChangeTypeLabel({
      ...change, change_type: "added",
    })).toBe("新增");
    expect(briefChangeTypeLabel({
      ...change, change_type: "removed",
    })).toBe("删除");
    expect(briefValueText(["已有用户表", "支持 SSO"]))
      .toBe("已有用户表；支持 SSO");
    expect(briefValueText([])).toBe("（空）");
    expect(briefValueText(null)).toBe("（空）");
  });
});

describe("ClarificationLedgerPanel brief changes", () => {
  it("shows changed fields with assumptions and risks highlighted", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], WITH_BRIEF_CHANGES);
    expect(html).toContain("简报变化：3");
    expect(html).toContain("假设");
    expect(html).toContain("风险");
    expect(html).toContain("修改");
    expect(html).toContain("删除");
    expect(html).toContain("已有用户表；支持 SSO");
    expect(html).toContain("会话固定");
    // assumptions/risks 有单独的高亮标记。
    expect(html).toContain("ibc-ledger-brief-sensitive");
  });

  it("shows brief changes that have no current round as unattached", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], WITH_BRIEF_CHANGES);
    expect(html).toContain("未归属当前轮的简报变化");
    expect(html).toContain("目标");
    expect(html).toContain("新增");
    expect(html).toContain("实现登录");
  });

  it("does not show a brief-change summary when nothing changed", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], LEDGER);
    expect(html).not.toContain("简报变化：");
    expect(html).not.toContain("未归属当前轮的简报变化");
  });
});

const WITH_METRICS: ClarificationLedger = {
  ...WITH_BRIEF_CHANGES,
  metrics: {
    rounds: 2,
    recorded_rounds: 2,
    questions_by_dimension: {
      goal: 0,
      true_intent: 0,
      non_goals: 0,
      constraints: 1,
      acceptance: 1,
      assumptions: 0,
      risks: 0,
      delivery_basis: 0,
      other: 0,
    },
    answered: 2,
    unanswered: 0,
    unlinked: 0,
    recommended: {
      questions: 2,
      answered: 2,
      accepted: 1,
      declined: 1,
      acceptance_rate: 0.5,
    },
    brief_changes_by_round: [
      { round: 1, fields: ["assumptions", "risks"], count: 2 },
    ],
    unattached_brief_fields: ["goal"],
    assumptions_at_confirmation: 2,
    risks_at_confirmation: 0,
  },
};

describe("clarification metric labels", () => {
  it("labels known dimensions and falls back to the raw key", () => {
    expect(coverageWarningLabel("constraints")).toBe("约束");
    expect(coverageWarningLabel("delivery_basis")).toBe("交付依据");
    expect(coverageWarningLabel("mystery")).toBe("mystery");
  });

  it("aligns structured-answer question ids with the backend fallback", () => {
    expect(resolveQuestionIds([{ id: "scope" }, { id: null }, {}]))
      .toEqual(["scope", "q2", "q3"]);
    // 重复题号与后端 `_question_identity` 一样追加数字后缀。
    expect(resolveQuestionIds([{ id: "dup" }, { id: "dup" }, { id: "dup" }]))
      .toEqual(["dup", "dup-2", "dup-3"]);
  });

  it("formats the acceptance rate as a percentage", () => {
    expect(formatAcceptanceRate(0.5)).toBe("50%");
    expect(formatAcceptanceRate(1)).toBe("100%");
    expect(formatAcceptanceRate(0)).toBe("0%");
    expect(formatAcceptanceRate(null)).toBe("—");
    expect(formatAcceptanceRate(undefined)).toBe("—");
  });
});

describe("ClarificationLedgerPanel metrics", () => {
  it("shows explainable counts with no composite score", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], WITH_METRICS);
    expect(html).toContain("澄清指标");
    expect(html).toContain("维度覆盖：约束 1 · 验收 1");
    expect(html).toContain("推荐采纳率：50%（采纳 1 / 已选择 2）");
    expect(html).toContain("每轮简报变更：第 1 轮 2 项（假设、风险）");
    expect(html).toContain("未归属轮次：目标");
    expect(html).toContain("确认时：假设 2 · 风险 0");
    expect(html).not.toContain("总分");
    expect(html).not.toContain("排名");
  });

  it("renders no metrics block when the switch is off", () => {
    expect(render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: false }], WITH_METRICS)).toBe("");
  });

  it("renders no metrics block when the read model omits metrics", () => {
    const html = render(
      [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }], LEDGER);
    expect(html).not.toContain("澄清指标");
  });
});

// ---- #351 确认前假设/风险范围影响 -----------------------------------------

describe("scopeAckRequired", () => {
  const ON = [{ key: CLARIFY_LEDGER_UI_FLAG, value: true }];
  const OFF = [{ key: CLARIFY_LEDGER_UI_FLAG, value: false }];

  it("requires ack only when the flag is on and assumptions/risks changed", () => {
    expect(scopeAckRequired(ON, {
      ...LEDGER.summary, assumption_changes: 1,
    })).toBe(true);
    expect(scopeAckRequired(ON, {
      ...LEDGER.summary, risk_changes: 2,
    })).toBe(true);
    expect(scopeAckRequired(ON, {
      ...LEDGER.summary, assumption_changes: 0, risk_changes: 0,
    })).toBe(false);
    expect(scopeAckRequired(ON, null)).toBe(false);
    expect(scopeAckRequired(ON, undefined)).toBe(false);
  });

  it("never requires ack with the flag off", () => {
    expect(scopeAckRequired(OFF, {
      ...LEDGER.summary, assumption_changes: 3, risk_changes: 3,
    })).toBe(false);
    expect(scopeAckRequired(undefined, {
      ...LEDGER.summary, assumption_changes: 3,
    })).toBe(false);
  });
});

describe("confirmBlockedByScopeAck", () => {
  it("blocks only when acknowledgment is required and unchecked", () => {
    expect(confirmBlockedByScopeAck(true, false)).toBe(true);
    expect(confirmBlockedByScopeAck(true, true)).toBe(false);
    expect(confirmBlockedByScopeAck(false, false)).toBe(false);
  });
});

function renderScopeAck(required: boolean, checked: boolean): string {
  return renderToStaticMarkup(createElement(ScopeImpactAck, {
    required, checked, disabled: false, onChange: () => {},
  }));
}

describe("ScopeImpactAck", () => {
  it("renders nothing when not required", () => {
    expect(renderScopeAck(false, false)).toBe("");
  });

  it("renders an unchecked explicit acknowledgment checkbox", () => {
    const html = renderScopeAck(true, false);
    expect(html).toContain("已查看并接受假设/风险变化");
    expect(html).toContain('type="checkbox"');
    expect(html).not.toContain("checked");
  });

  it("reflects the checked state", () => {
    expect(renderScopeAck(true, true)).toContain("checked");
  });
});
