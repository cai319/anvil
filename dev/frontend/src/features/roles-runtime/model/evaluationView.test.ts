import { describe, expect, it } from "vitest";
import type { RoleEvaluation } from "../../tasks/api/tasks";
import {
  HUMAN_COMMENT_MAX,
  HUMAN_SCORE_ANCHORS,
  annotationSubmission,
  calibrationTaskEligible,
  confidenceDisplay,
  dimensionRows,
  evidenceItems,
  humanDecisionBadge,
  insufficientReasons,
  policyKindLabel,
  roleEvaluationCalibrationEnabled,
  roleEvaluationHumanEnabled,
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

describe("human calibration flags", () => {
  const ui = { key: "role_evaluation_ui", value: true };
  const human = { key: "role_evaluation_human", value: true };

  it("reads the human flag independently of the read-only flag", () => {
    expect(roleEvaluationHumanEnabled([])).toBe(false);
    expect(roleEvaluationHumanEnabled([human])).toBe(true);
    expect(roleEvaluationHumanEnabled([{ key: "role_evaluation_human", value: false }]))
      .toBe(false);
  });

  it("requires both flags before exposing any calibration UI", () => {
    expect(roleEvaluationCalibrationEnabled([ui])).toBe(false);
    expect(roleEvaluationCalibrationEnabled([human])).toBe(false);
    expect(roleEvaluationCalibrationEnabled([ui, human])).toBe(true);
  });

  it("only offers calibration on done, never on closed", () => {
    expect(calibrationTaskEligible("done")).toBe(true);
    for (const status of ["closed", "running", "blocked", "", null, undefined])
      expect(calibrationTaskEligible(status)).toBe(false);
  });

  it("exposes the shared 1–5 anchors", () => {
    expect(HUMAN_SCORE_ANCHORS.map((anchor) => anchor.score))
      .toEqual([1, 2, 3, 4, 5]);
    expect(HUMAN_SCORE_ANCHORS[0].label).toBe("明显不合格");
    expect(HUMAN_SCORE_ANCHORS[4].label).toBe("优秀");
  });
});

describe("annotationSubmission", () => {
  it("accepts the system score only when a score exists", () => {
    expect(annotationSubmission("accepted", null, "", 4.25)).toEqual({
      ok: true, error: null, body: { kind: "accepted" },
    });
    const rejected = annotationSubmission("accepted", null, "", null);
    expect(rejected.ok).toBe(false);
    expect(rejected.body).toBeNull();
    expect(rejected.error).toContain("系统分缺失");
  });

  it("trims an optional comment and keeps it under the limit", () => {
    expect(annotationSubmission("accepted", null, "  同步  ", 3.5)).toEqual({
      ok: true, error: null, body: { kind: "accepted", comment: "同步" },
    });
  });

  it("requires an integer 1–5 score for adjusted", () => {
    for (const score of [null, 0, 6, 3.5, Number.NaN]) {
      const result = annotationSubmission("adjusted", score as number | null, "", 2);
      expect(result.ok).toBe(false);
    }
    expect(annotationSubmission("adjusted", 4, "", 2)).toEqual({
      ok: true, error: null, body: { kind: "adjusted", score: 4 },
    });
    expect(annotationSubmission("adjusted", 4, " 有偏差 ", 2)).toEqual({
      ok: true, error: null,
      body: { kind: "adjusted", score: 4, comment: "有偏差" },
    });
  });

  it("skips without writing a score or comment", () => {
    expect(annotationSubmission("skipped", 5, "ignored", 2)).toEqual({
      ok: true, error: null, body: { kind: "skipped" },
    });
  });

  it("rejects overlong comments and unknown actions", () => {
    const long = "x".repeat(HUMAN_COMMENT_MAX + 1);
    expect(annotationSubmission("accepted", null, long, 4).ok).toBe(false);
    expect(annotationSubmission("dismissed", null, "", 4).ok).toBe(false);
  });
});

describe("humanDecisionBadge", () => {
  it("is absent until a decision exists", () => {
    expect(humanDecisionBadge(evaluation())).toBeNull();
    expect(humanDecisionBadge(evaluation({ human_annotation: null }))).toBeNull();
  });

  it("marks an accepted system score", () => {
    expect(humanDecisionBadge(evaluation({
      human_score: 4.25,
      human_annotation: { kind: "accepted", score: 4.25, comment: "同意" },
    }))).toEqual({
      kind: "accepted", label: "已采纳系统分", scoreText: "4.3 / 5",
      deltaText: "与系统分一致", comment: "同意", tone: "accepted",
    });
  });

  it("shows an adjusted score and its delta from the system score", () => {
    expect(humanDecisionBadge(evaluation({
      delta: -0.4,
      human_score: 3.8,
      human_annotation: { kind: "adjusted", score: 3.8 },
    }))).toEqual({
      kind: "adjusted", label: "已调整人工评分", scoreText: "3.8 / 5",
      deltaText: "较系统分 -0.4", comment: null, tone: "adjusted",
    });
    // Falls back to computing the delta when the read model omits it.
    expect(humanDecisionBadge(evaluation({
      system_score: 3,
      human_annotation: { kind: "adjusted", score: 4.1 },
    }))?.deltaText).toBe("较系统分 +1.1");
  });

  it("shows skipped without a score and never re-prompts", () => {
    expect(humanDecisionBadge(evaluation({
      human_annotation: { kind: "skipped" },
    }))).toEqual({
      kind: "skipped", label: "已跳过人工校准", scoreText: null,
      deltaText: null, comment: null, tone: "skipped",
    });
  });

  it("keeps an unknown future kind visible", () => {
    const badge = humanDecisionBadge(evaluation({
      human_annotation: { kind: "flagged", score: 2 },
    }));
    expect(badge?.label).toContain("flagged");
    expect(badge?.scoreText).toBe("2.0 / 5");
  });
});
