import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ClarificationState, IntentBrief } from "../../../app/api";
import { IntentBriefCard } from "../components/IntentBriefCard";
import {
  briefContentOnly,
  effectiveBriefState,
  visibleGateReasons,
} from "./clarifyBrief";

function state(overrides: Partial<ClarificationState> = {}): ClarificationState {
  return {
    task_id: "T-1",
    status: "in_progress",
    version: 4,
    round: 2,
    max_rounds: 10,
    brief: {
      goal: "实现登录",
      true_intent: "安全登录",
      acceptance: ["登录成功"],
      weight: "standard",
      plan_shape: "auto",
      open_questions: ["旧浏览器不覆盖"],
      question_decisions: [
        { id: "q-old", text: "旧浏览器不覆盖", status: "accepted", decided_by: "human",
          decided_at: "2026-12-17T00:00:00+00:00" },
      ],
    },
    content: {
      goal: "实现登录",
      true_intent: "安全登录",
      acceptance: ["登录成功"],
      weight: "standard",
      plan_shape: "auto",
    },
    brief_version: 4,
    ready: true,
    questions: {
      blocking: [],
      open: [
        { id: "q-new", text: "新开放问题", status: "open", blocking: false },
      ],
      accepted: [
        { id: "q-old", text: "旧浏览器不覆盖", status: "accepted", blocking: false,
          decided_by: "human", decided_at: "2026-12-17T00:00:00+00:00" },
      ],
      resolved: [],
    },
    gate: {
      can_confirm: true,
      reasons: [
        { code: "unaccepted_questions", question_ids: ["q-new"] },
      ],
    },
    status_label: "澄清中",
    action_hint: { kind: "accept_open", question_ids: ["q-new"] },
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

describe("content-only brief editing", () => {
  it("sends only editable BriefContent fields and drops question state", () => {
    const draft: IntentBrief = {
      goal: "新目标",
      true_intent: "新意图",
      non_goals: ["不做注册"],
      constraints: ["只读"],
      acceptance: ["验收一"],
      assumptions: ["假设一"],
      risks: ["风险一"],
      weight: "strict",
      weight_rationale: "高风险",
      plan_shape: "loop",
      plan_shape_rationale: "分批收敛",
      open_questions: ["[已接受] 文本伪造", "新未决项"],
      question_decisions: [{ id: "q-old" }],
      basis_hash: "stale-hash",
      confirmed_at: "2000-01-01T00:00:00+00:00",
      confirmed_by: "human",
    };
    expect(briefContentOnly(draft)).toEqual({
      goal: "新目标",
      true_intent: "新意图",
      non_goals: ["不做注册"],
      constraints: ["只读"],
      acceptance: ["验收一"],
      assumptions: ["假设一"],
      risks: ["风险一"],
      weight: "strict",
      weight_rationale: "高风险",
      plan_shape: "loop",
      plan_shape_rationale: "分批收敛",
    });
  });

  it("uses the backend-validated projection as the draft gate while editing", () => {
    const stored = state();
    const validated = state({
      content: { ...stored.content!, acceptance: [] },
      ready: false,
      missing_fields: ["acceptance"],
      gate: {
        can_confirm: false,
        reasons: [
          { code: "brief_missing_fields", fields: ["acceptance"] },
          { code: "unaccepted_questions", question_ids: ["q-new"] },
        ],
      },
    });
    expect(effectiveBriefState(stored, true, validated)).toBe(validated);
    expect(effectiveBriefState(stored, false, validated)).toBe(stored);
    expect(effectiveBriefState(stored, true, null)).toBe(stored);
    expect(visibleGateReasons(validated)).toEqual([
      "简报缺少必填字段：验收标准",
      "还有待接受的开放问题：新开放问题",
    ]);
  });
});

describe("IntentBriefCard post-confirm / stale handoff rendering", () => {
  function render(value: ClarificationState, editing = false): string {
    return renderToStaticMarkup(createElement(IntentBriefCard, {
      taskId: value.task_id,
      state: value,
      planningActive: false,
      draftPending: false,
      hasWorkflow: false,
      onChanged: () => {},
      initialExpanded: true,
      initialEditing: editing,
    }));
  }

  it("shows accepted decisions as terminal and only gates newly open questions", () => {
    const html = render(state());
    expect(html).toContain("已接受：旧浏览器不覆盖");
    expect(html).toContain("还有待接受的开放问题：新开放问题");
    expect(html).not.toContain("还有待接受的开放问题：旧浏览器不覆盖");
    // Open-only state keeps confirm reachable (accept-and-confirm) and shows
    // the unaccepted reason as a visible notice.
    expect(html).not.toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);
    expect(html).toContain("点击「确认规划」将同时接受以上开放问题");
  });

  it("edits brief content only and never seeds question state into the editor", () => {
    const html = render(state(), true);
    expect(html).toContain("仅编辑简报内容字段");
    const editor = html.match(/<textarea[^>]*>([\s\S]*?)<\/textarea>/);
    expect(editor).not.toBeNull();
    expect(editor![1]).toContain("实现登录");
    expect(editor![1]).not.toContain("旧浏览器不覆盖");
    expect(editor![1]).not.toContain("open_questions");
    expect(editor![1]).not.toContain("question_decisions");
  });

  it("renders stale re-entry with accepted questions not blocking confirm", () => {
    const html = render(state({
      status: "stale",
      status_label: "简报已过期",
      stale_reason: "任务定义已变更",
      questions: {
        blocking: [],
        open: [],
        accepted: [{
          id: "q-old", text: "旧浏览器不覆盖", status: "accepted", blocking: false,
          decided_by: "human", decided_at: "2026-12-17T00:00:00+00:00",
        }],
        resolved: [],
      },
      gate: { can_confirm: true, reasons: [] },
      action_hint: { kind: "confirm", question_ids: [] },
      can_confirm: true,
    }));
    expect(html).toContain("已接受：旧浏览器不覆盖");
    expect(html).not.toContain("确认规划禁用原因");
    expect(html).not.toMatch(/<button[^>]*disabled=""[^>]*>确认规划<\/button>/);
  });
});

describe("clarification draft validation API shape", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  function memoryStorage() {
    const store = new Map<string, string>();
    return {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => { store.set(key, value); },
      removeItem: (key: string) => { store.delete(key); },
      clear: () => { store.clear(); },
    };
  }

  function okResponse(body: unknown): Response {
    return {
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => body,
      text: async () => JSON.stringify(body),
    } as unknown as Response;
  }

  beforeEach(() => {
    vi.resetModules();
    fetchMock = vi.fn(async () => okResponse(state()));
    vi.stubGlobal("localStorage", memoryStorage());
    vi.stubGlobal("window", { fetch: fetchMock });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts only content fields plus weight/plan_shape to the validate endpoint", async () => {
    const { tasksApi } = await import("../api/tasks");
    const result = await tasksApi.validateClarificationDraft(
      "T-1",
      {
        goal: "实现登录",
        open_questions: ["[阻塞] 不应发送"],
        question_decisions: [{ id: "q-old" }],
      },
      { weight: "strict", plan_shape: "loop" },
    );
    expect(result.gate?.reasons).toHaveLength(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/tasks/T-1/clarification/draft/validate");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({
      brief: { goal: "实现登录" },
      weight: "strict",
      plan_shape: "loop",
    });
  });
});
