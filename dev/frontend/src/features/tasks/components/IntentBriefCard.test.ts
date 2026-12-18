import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ClarificationState } from "../../../app/api";
import { IntentBriefCard, QuestionMeta } from "./IntentBriefCard";

function briefState(overrides: Partial<ClarificationState> = {}): ClarificationState {
  return {
    task_id: "T-1",
    status: "in_progress",
    version: 3,
    round: 1,
    max_rounds: 10,
    brief: {
      goal: "实现登录",
      true_intent: "安全登录",
      acceptance: ["登录成功"],
      weight: "standard",
      plan_shape: "auto",
      open_questions: ["是否支持 SSO"],
    },
    content: {
      goal: "实现登录",
      true_intent: "安全登录",
      acceptance: ["登录成功"],
      weight: "standard",
      plan_shape: "auto",
    },
    brief_version: 3,
    ready: true,
    questions: {
      blocking: [
        { id: "q-block", text: "证据不足时算完成吗？", status: "blocking", blocking: true, dimension: "acceptance" },
      ],
      open: [
        { id: "q-open", text: "是否支持 SSO", status: "open", blocking: false, dimension: "non_goals" },
      ],
      accepted: [],
      resolved: [],
    },
    gate: {
      can_confirm: false,
      reasons: [
        { code: "blocking_questions", question_ids: ["q-block"] },
        { code: "unaccepted_questions", question_ids: ["q-open"] },
      ],
    },
    status_label: "系统状态：澄清中",
    action_hint: { kind: "resolve_blocking", question_ids: ["q-block"] },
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

function render(state: ClarificationState): string {
  return renderToStaticMarkup(createElement(IntentBriefCard, {
    taskId: state.task_id,
    state,
    planningActive: false,
    draftPending: false,
    hasWorkflow: false,
    onChanged: () => {},
  }));
}

describe("IntentBriefCard renders BriefState projection", () => {
  it("shows server status label and visible gate reasons next to confirm", () => {
    const html = render(briefState());
    expect(html).toContain("系统状态：澄清中");
    expect(html).toContain("确认规划禁用原因");
    expect(html).toContain("存在阻塞性开放问题，需先解决：证据不足时算完成吗？");
    expect(html).toContain("还有待接受的开放问题：是否支持 SSO");
    // The reason is visible text, not only in a hover title.
    expect(html).toMatch(/<li>存在阻塞性开放问题，需先解决：证据不足时算完成吗？<\/li>/);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);
  });

  it("groups blocking and open questions and offers server accept actions", () => {
    const html = render(briefState());
    expect(html).toContain("证据不足时算完成吗？");
    expect(html).toContain("是否支持 SSO");
    expect(html).toContain("接受开放问题");
    // No local acknowledgement checkbox state.
    expect(html).not.toContain('type="checkbox"');
    expect(html).not.toContain("我已接受这些开放问题");
    // Action hint is rendered from the server projection.
    expect(html).toContain("请先解决阻塞性开放问题");
  });

  it("renders question dimension and blocking/awaiting-acceptance status", () => {
    const blocking = renderToStaticMarkup(createElement(QuestionMeta, {
      dimension: "acceptance", status: "blocking", blocking: true,
    }));
    expect(blocking).toContain("验收");
    expect(blocking).toContain("阻塞");

    const open = renderToStaticMarkup(createElement(QuestionMeta, {
      dimension: "non_goals", status: "open", blocking: false,
    }));
    expect(open).toContain("非目标");
    expect(open).toContain("待接受");

    const accepted = renderToStaticMarkup(createElement(QuestionMeta, {
      dimension: "risks", status: "accepted", blocking: false,
    }));
    expect(accepted).toContain("风险");
    expect(accepted).toContain("已接受");
  });

  it("confirms only from server gate.can_confirm and never re-derives from text", () => {
    const blockedHtml = render(briefState({
      ready: true,
      can_confirm: true,
      gate: { can_confirm: false, reasons: [
        { code: "unaccepted_questions", question_ids: ["q-open"] },
      ] },
    }));
    expect(blockedHtml).toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);

    const readyHtml = render(briefState({
      questions: { blocking: [], open: [], accepted: [], resolved: [] },
      gate: { can_confirm: true, reasons: [] },
      status_label: "简报已就绪",
      action_hint: { kind: "confirm", question_ids: [] },
    }));
    expect(readyHtml).toContain("简报已就绪");
    expect(readyHtml).not.toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);
  });

  it("enables confirm for open-only questions with visible notice and accept intent", () => {
    const html = render(briefState({
      questions: {
        blocking: [],
        open: [
          { id: "q-open", text: "是否支持 SSO", status: "open", blocking: false, dimension: "non_goals" },
        ],
        accepted: [],
        resolved: [],
      },
      gate: {
        can_confirm: true,
        reasons: [
          { code: "unaccepted_questions", question_ids: ["q-open"] },
        ],
      },
      can_confirm: true,
      action_hint: { kind: "accept_open", question_ids: ["q-open"] },
    }));
    // Confirm is reachable; the reason stays visible as a notice and the
    // click accepts the open questions atomically.
    expect(html).not.toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);
    expect(html).toContain("还有待接受的开放问题：是否支持 SSO");
    expect(html).toContain('aria-label="确认规划提示"');
    expect(html).toContain("点击「确认规划」将同时接受以上开放问题");
    // Separate per-question accept remains available.
    expect(html).toContain("接受开放问题");
  });

  it("enables confirm when every question is accepted and shows no unaccepted reason", () => {
    const html = render(briefState({
      brief: {
        goal: "实现登录",
        true_intent: "安全登录",
        acceptance: ["登录成功"],
        weight: "standard",
        plan_shape: "auto",
        open_questions: ["[已接受] 是否支持 SSO"],
      },
      questions: {
        blocking: [],
        open: [],
        accepted: [
          {
            id: "q-open",
            text: "是否支持 SSO",
            status: "accepted",
            blocking: false,
            dimension: "non_goals",
            decided_by: "human",
            decided_at: "2026-12-17T00:00:00+00:00",
          },
        ],
        resolved: [],
      },
      gate: { can_confirm: true, reasons: [] },
      can_confirm: true,
      status_label: "简报已就绪",
      action_hint: { kind: "confirm", question_ids: [] },
    }));
    expect(html).toContain("简报已就绪");
    expect(html).toContain("简报已就绪，可以确认规划");
    expect(html).not.toContain("确认规划禁用原因");
    expect(html).not.toContain("还有待接受的开放问题");
    expect(html).not.toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);
  });

  it("renders server status and hint instead of model text claiming acceptance", () => {
    const html = render(briefState({
      brief: {
        goal: "实现登录",
        true_intent: "安全登录",
        acceptance: ["登录成功"],
        weight: "standard",
        plan_shape: "auto",
        open_questions: ["[已接受] 是否支持 SSO", "模型声称已全部确认"],
      },
      status_label: "系统状态：澄清中",
      action_hint: { kind: "accept_open", question_ids: ["q-open"] },
    }));
    expect(html).toContain("系统状态：澄清中");
    expect(html).toContain("请接受待处理的开放问题");
    expect(html).toContain("还有待接受的开放问题：是否支持 SSO");
    expect(html).not.toContain("模型声称已全部确认");
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);
  });
});
