import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ClarificationState } from "./api/client";
import { IntentBriefCard } from "./components/IntentBriefCard";

function state(overrides: Partial<ClarificationState> = {}): ClarificationState {
  return {
    task_id: "T-COV",
    status: "in_progress",
    version: 2,
    round: 1,
    max_rounds: 10,
    brief: {
      goal: "实现登录",
      true_intent: "安全登录",
      acceptance: ["登录成功"],
      constraints: ["沿用现有会话表"],
      risks: ["会话固定"],
      weight: "strict",
      plan_shape: "auto",
    },
    content: {
      goal: "实现登录",
      true_intent: "安全登录",
      acceptance: ["登录成功"],
      constraints: ["沿用现有会话表"],
      risks: ["会话固定"],
      weight: "strict",
      plan_shape: "auto",
    },
    brief_version: 2,
    ready: true,
    missing_fields: [],
    questions: { blocking: [], open: [], accepted: [], resolved: [] },
    gate: { can_confirm: true, reasons: [] },
    status_label: "澄清中",
    action_hint: { kind: "confirm", question_ids: [] },
    weight: "strict",
    weight_source: "cindy",
    plan_shape: "auto",
    waiting_for_human: false,
    thinking: false,
    stale_reason: null,
    can_start: false,
    can_confirm: true,
    can_skip: true,
    can_edit: true,
    ...overrides,
  } as ClarificationState;
}

function renderCard(value: ClarificationState, expanded: boolean): string {
  return renderToStaticMarkup(createElement(IntentBriefCard, {
    taskId: value.task_id,
    state: value,
    planningActive: false,
    draftPending: false,
    hasWorkflow: false,
    onChanged: () => {},
    initialExpanded: expanded,
  }));
}

describe("IntentBriefCard coverage details (#462)", () => {
  const measurable = state({
    coverage: {
      measurable: true,
      covered: ["goal"],
      gaps: [
        { dimension: "constraints", reason: "no_answered_question" },
        { dimension: "risks", reason: "no_answered_question" },
      ],
      unclassified_questions: 0,
    },
  });

  it("moves measurable gaps out of the top bar into expanded details", () => {
    const collapsed = renderCard(measurable, false);
    expect(collapsed).not.toContain("尚未就结构化问题确认");
    expect(collapsed).not.toContain("未覆盖");
    const expanded = renderCard(measurable, true);
    expect(expanded).toContain("尚未就结构化问题确认：约束");
    expect(expanded).toContain("尚未就结构化问题确认：风险");
    expect(expanded).toContain("不阻塞确认");
    expect(expanded).not.toContain("未覆盖");
  });

  it("shows unmeasurable history honestly without per-dimension conclusions", () => {
    const legacy = state({
      coverage: {
        measurable: false,
        covered: [],
        gaps: [{ dimension: "risks", reason: "no_answered_question" }],
        unclassified_questions: 3,
      },
    });
    const collapsed = renderCard(legacy, false);
    expect(collapsed).not.toContain("历史问题未标注维度");
    const expanded = renderCard(legacy, true);
    expect(expanded).toContain("历史问题未标注维度，无法计算覆盖度");
    expect(expanded).not.toContain("尚未就结构化问题确认");
    expect(expanded).not.toContain("未覆盖");
  });
});
