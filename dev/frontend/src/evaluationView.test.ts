import { describe, expect, it } from "vitest";
import type { RoleEvaluation } from "./api/tasks";
import {
  confidenceDisplay,
  dimensionRows,
  evidenceItems,
  insufficientReasons,
  policyKindLabel,
  roleEvaluationUiEnabled,
  scoreDisplay,
} from "./evaluationView";

function evaluation(patch: Partial<RoleEvaluation> = {}): RoleEvaluation {
  return {
    evaluation_id: "ev-1",
    role_slug: "dev",
    completion_key: "done:1",
    completion_status: "done",
    policy_kind: "executor",
    policy_version: "ree-v1",
    status: "scored",
    system_score: 4.25,
    system_confidence: 0.62,
    low_confidence: false,
    insufficient_evidence: false,
    breakdown: {
      policy_kind: "executor",
      dimensions: [{
        dimension: "own_step_acceptance",
        weight: 0.35,
        raw: 1,
        normalized: 1,
        contribution: 0.35,
        evidence: { approved: 2, owned: 2 },
      }],
      insufficient_reasons: [],
    },
    evidence: {
      owned_steps: ["S1", "S2"],
      reviews: { total: 3, approved: 2, rejected: 1 },
      tokens: 1234,
    },
    ...patch,
  };
}

function insufficient(patch: Partial<RoleEvaluation> = {}): RoleEvaluation {
  return evaluation({
    status: "insufficient_evidence",
    system_score: null,
    system_confidence: 0,
    low_confidence: true,
    insufficient_evidence: true,
    breakdown: {
      policy_kind: "executor",
      dimensions: [],
      insufficient_reasons: ["no_owned_steps"],
    },
    evidence: { owned_steps: [] },
    ...patch,
  });
}

describe("roleEvaluationUiEnabled", () => {
  it("is off by default when the flag is missing or falsy", () => {
    expect(roleEvaluationUiEnabled([])).toBe(false);
    expect(roleEvaluationUiEnabled(null)).toBe(false);
    expect(roleEvaluationUiEnabled([
      { key: "role_evaluation_ui", value: false },
    ])).toBe(false);
  });

  it("is on only when the registered flag is true", () => {
    expect(roleEvaluationUiEnabled([
      { key: "other_flag", value: true },
      { key: "role_evaluation_ui", value: true },
    ])).toBe(true);
  });
});

describe("scoreDisplay", () => {
  it("shows the numeric system score for a scored role", () => {
    expect(scoreDisplay(evaluation())).toEqual({
      insufficient: false, text: "4.3", suffix: "/ 5",
    });
  });

  it("shows insufficient evidence instead of 0 when there is no score", () => {
    expect(scoreDisplay(insufficient())).toEqual({
      insufficient: true, text: "证据不足", suffix: "",
    });
    // A missing score is insufficient even if the status flag drifts.
    expect(scoreDisplay(evaluation({ system_score: null })).insufficient).toBe(true);
  });
});

describe("confidenceDisplay", () => {
  it("rounds confidence to a percentage and flags low confidence", () => {
    expect(confidenceDisplay(evaluation())).toEqual({
      percent: 62, low: false, label: "置信度",
    });
    expect(confidenceDisplay(evaluation({
      system_confidence: 0.3, low_confidence: true,
    }))).toEqual({ percent: 30, low: true, label: "低置信度" });
  });

  it("treats a server low_confidence flag as authoritative", () => {
    expect(confidenceDisplay(evaluation({
      system_confidence: 0.9, low_confidence: true,
    })).low).toBe(true);
  });
});

describe("policyKindLabel", () => {
  it("maps known policy kinds and falls back to the raw value", () => {
    expect(policyKindLabel("executor")).toBe("执行策略");
    expect(policyKindLabel("planner")).toBe("计划策略");
    expect(policyKindLabel("aggregation")).toBe("聚合策略");
    expect(policyKindLabel("custom")).toBe("custom");
    expect(policyKindLabel("")).toBe("未知策略");
  });
});

describe("dimensionRows", () => {
  it("returns labelled rows with raw/normalized/weight/contribution", () => {
    expect(dimensionRows(evaluation().breakdown)).toEqual([{
      name: "own_step_acceptance",
      label: "自有步骤验收",
      weight: 0.35,
      raw: 1,
      normalized: 1,
      contribution: 0.35,
    }]);
  });

  it("returns an empty list for insufficient evidence", () => {
    expect(dimensionRows(insufficient().breakdown)).toEqual([]);
  });
});

describe("evidenceItems", () => {
  it("links owned steps and reports reviews and cost", () => {
    const items = evidenceItems(evaluation(), "T-1");
    expect(items).toEqual([
      { key: "step:S1", label: "步骤 S1", kind: "step",
        href: "/tasks/T-1?tab=workflow" },
      { key: "step:S2", label: "步骤 S2", kind: "step",
        href: "/tasks/T-1?tab=workflow" },
      { key: "reviews", label: "评审 3 次 · 驳回 1", kind: "review" },
      { key: "cost", label: "成本 1,234 tokens", kind: "cost" },
    ]);
  });

  it("describes planner draft and plan evidence", () => {
    const items = evidenceItems(evaluation({
      policy_kind: "planner",
      evidence: {
        planner_evidence: { draft_id: "D-9", revision_count: 2 },
        plan_steps: ["P1", "P2", "P3"],
        downstream_steps: [{ step_id: "S1" }, { step_id: "S2" }],
        tokens: 500,
      },
    }), "T-2");
    expect(items.map((item) => item.label)).toEqual([
      "计划草案 D-9",
      "计划 3 步",
      "下游 2 步",
      "成本 500 tokens",
    ]);
    expect(items[1].href).toBe("/tasks/T-2?tab=workflow");
  });

  it("returns an empty list when a role has no evidence", () => {
    expect(evidenceItems(insufficient(), "T-3")).toEqual([]);
  });
});

describe("insufficientReasons", () => {
  it("humanizes known reasons and keeps unknown ones", () => {
    expect(insufficientReasons(insufficient())).toEqual([
      "该角色在本任务最终工作流中没有自有步骤",
    ]);
    expect(insufficientReasons(insufficient({
      breakdown: {
        insufficient_reasons: ["no_engine_evidence", "something_new"],
      },
    }))).toEqual([
      "自有步骤没有可归因的引擎证据",
      "something_new",
    ]);
  });
});
