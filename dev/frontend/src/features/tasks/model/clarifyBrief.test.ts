import { describe, expect, it } from "vitest";
import type { ClarificationState } from "../../../app/api";
import {
  actionHintText,
  briefQuestions,
  clarificationStatusLabel,
  confirmAcceptIntent,
  expectedVersionOf,
  gateCanConfirm,
  isJsonObject,
  visibleGateReasons,
} from "./clarifyBrief";

function state(overrides: Partial<ClarificationState> = {}): ClarificationState {
  return {
    task_id: "T-1",
    status: "in_progress",
    version: 2,
    round: 1,
    max_rounds: 10,
    brief: { goal: "g" },
    brief_version: 2,
    ready: true,
    questions: { blocking: [], open: [], accepted: [], resolved: [] },
    gate: { can_confirm: false, reasons: [] },
    status_label: "系统澄清中",
    action_hint: { kind: "accept_open", question_ids: ["q-1"] },
    weight: "standard",
    weight_source: "human",
    plan_shape: "auto",
    waiting_for_human: false,
    thinking: false,
    stale_reason: null,
    can_start: false,
    can_confirm: false,
    can_skip: true,
    can_edit: true,
    ...overrides,
  } as ClarificationState;
}

describe("clarify brief projection helpers", () => {
  it("reads status label and gate only from the server projection", () => {
    const value = state({
      status_label: "后端唯一状态文案",
      gate: { can_confirm: false, reasons: [
        { code: "blocking_questions", question_ids: ["q-b"] },
        { code: "unaccepted_questions", question_ids: ["q-o"] },
      ] },
      questions: {
        blocking: [{ id: "q-b", text: "阻塞问题", status: "blocking", blocking: true }],
        open: [{ id: "q-o", text: "待接受问题", status: "open", blocking: false }],
        accepted: [],
        resolved: [],
      },
    });
    expect(clarificationStatusLabel(value)).toBe("后端唯一状态文案");
    expect(gateCanConfirm(value)).toBe(false);
    expect(visibleGateReasons(value)).toEqual([
      "存在阻塞性开放问题，需先解决：阻塞问题",
      "还有待接受的开放问题：待接受问题",
    ]);
    expect(briefQuestions(value).blocking).toHaveLength(1);
    expect(actionHintText(value)).toBe("请接受待处理的开放问题");
  });

  it("uses server gate.can_confirm when it is present", () => {
    expect(gateCanConfirm(state({
      can_confirm: true,
      gate: { can_confirm: false, reasons: [
        { code: "blocking_questions", question_ids: [] },
      ] },
    }))).toBe(false);
    expect(gateCanConfirm(state({
      can_confirm: false,
      gate: { can_confirm: true, reasons: [] },
    }))).toBe(true);
  });

  it("formats missing field and unknown gate reasons", () => {
    const value = state({
      gate: { can_confirm: false, reasons: [
        { code: "brief_missing_fields", fields: ["acceptance", "weight"] },
        { code: "future_reason" },
      ] },
    });
    expect(visibleGateReasons(value)).toEqual([
      "简报缺少必填字段：验收标准、流程强度",
      "future_reason",
    ]);
  });

  it("only does JSON syntax precheck while editing", () => {
    expect(isJsonObject('{"goal":"g"}')).toBe(true);
    expect(isJsonObject("[]")).toBe(false);
    expect(isJsonObject("{bad")).toBe(false);
  });
});

describe("confirm accept intent and expected version", () => {
  const openQuestion = { id: "q-o", text: "待接受问题", status: "open" as const, blocking: false };

  it("sends accept intent when only non-blocking open questions remain", () => {
    const openOnly = state({
      gate: {
        can_confirm: true,
        reasons: [{ code: "unaccepted_questions", question_ids: ["q-o"] }],
      },
      questions: { blocking: [], open: [openQuestion], accepted: [], resolved: [] },
    });
    expect(confirmAcceptIntent(openOnly)).toBe(true);

    const blocked = state({
      gate: {
        can_confirm: false,
        reasons: [
          { code: "blocking_questions", question_ids: ["q-b"] },
          { code: "unaccepted_questions", question_ids: ["q-o"] },
        ],
      },
    });
    expect(confirmAcceptIntent(blocked)).toBe(false);

    const ready = state({
      gate: { can_confirm: true, reasons: [] },
      questions: { blocking: [], open: [], accepted: [], resolved: [] },
      can_confirm: true,
    });
    expect(confirmAcceptIntent(ready)).toBe(false);
  });

  it("reads the expected version from the state projection", () => {
    expect(expectedVersionOf(state({ version: 4, brief_version: 4 }))).toBe(4);
    expect(expectedVersionOf(state({ version: undefined, brief_version: 6 }))).toBe(6);
  });
});

it("explains strict answer gaps independently of non-blocking open questions", () => {
  const strict = state({
    weight: "strict",
    gate: { can_confirm: false, reasons: [
      { code: "strict_answers_required", fields: ["constraints", "risks"] },
      { code: "unaccepted_questions", question_ids: ["q-open"] },
    ] },
    action_hint: { kind: "ask_structured_questions", question_ids: [] },
  });
  expect(visibleGateReasons(strict)[0]).toContain("约束、风险");
  expect(actionHintText(strict)).toContain("逐项回答");
  expect(confirmAcceptIntent(strict)).toBe(false);
});
