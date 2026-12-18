import { describe, expect, it } from "vitest";
import {
  DECISION_LABELS,
  canAnswerDecision,
  canAutoDecide,
  decisionAuthorityLabel,
  decisionAuthorityShortLabel,
  decisionStateLabel,
  isHumanOnlyDecision,
  isReviewableSlice,
  normalizeDecisionState,
  requiresHumanApproval,
  resolveDecisionAuthority,
} from "./decisions";

describe("decision state rules", () => {
  it("labels every decision state and falls back to pending", () => {
    expect(decisionStateLabel("pending")).toBe("等待答复");
    expect(decisionStateLabel("answered")).toBe("已答复");
    expect(decisionStateLabel("superseded")).toBe("已被新请求取代");
    expect(decisionStateLabel("cancelled")).toBe("已取消");
    expect(decisionStateLabel(undefined)).toBe("等待答复");
    expect(decisionStateLabel("weird")).toBe("等待答复");
  });

  it("normalizes only the generated decision states", () => {
    expect(normalizeDecisionState("answered")).toBe("answered");
    expect(normalizeDecisionState("weird")).toBe("pending");
    expect(normalizeDecisionState(null)).toBe("pending");
  });

  it("only pending decisions are answerable", () => {
    expect(canAnswerDecision(undefined)).toBe(true);
    expect(canAnswerDecision("pending")).toBe(true);
    expect(canAnswerDecision("answered")).toBe(false);
    expect(canAnswerDecision("superseded")).toBe(false);
    expect(canAnswerDecision("cancelled")).toBe(false);
  });
});

describe("decision authority rules", () => {
  it("prefers packet authority, then step override, then gate/kind defaults", () => {
    expect(resolveDecisionAuthority(
      { decision_authority: "human", gate: false },
      { authority: "ai" },
    )).toBe("ai");
    expect(resolveDecisionAuthority({ decision_authority: "joint" })).toBe("joint");
    expect(resolveDecisionAuthority({ decision_authority: "", gate: true })).toBe("human");
    expect(resolveDecisionAuthority({ gate: false, kind: "decision" })).toBe("ai");
    expect(resolveDecisionAuthority({ gate: false, kind: "task" })).toBe("human");
    expect(resolveDecisionAuthority(null, null)).toBe("human");
    expect(resolveDecisionAuthority(
      { decision_authority: "bogus" },
      { authority: "bogus" },
    )).toBe("human");
  });

  it("labels the authority vocabulary", () => {
    expect(decisionAuthorityLabel("ai")).toBe("AI 决策");
    expect(decisionAuthorityLabel("human")).toBe("人工决策");
    expect(decisionAuthorityLabel("joint")).toBe("联合决策");
    expect(decisionAuthorityLabel("")).toBe("人工决策");
    expect(decisionAuthorityLabel("bogus")).toBe("人工决策");
    expect(decisionAuthorityShortLabel("ai")).toBe("AI");
    expect(decisionAuthorityShortLabel("human")).toBe("人工");
    expect(decisionAuthorityShortLabel("joint")).toBe("联合");
    expect(decisionAuthorityShortLabel("bogus")).toBe("人工");
  });

  it("keeps human-only gates non-downgradable", () => {
    expect(isHumanOnlyDecision({ gate: true })).toBe(true);
    expect(requiresHumanApproval({ gate: true })).toBe(true);
    expect(canAutoDecide({ gate: true })).toBe(false);
    expect(isHumanOnlyDecision({ kind: "decision" })).toBe(false);
    expect(canAutoDecide({ kind: "decision" })).toBe(true);
    expect(isHumanOnlyDecision({ decision_authority: "joint" })).toBe(false);
    expect(requiresHumanApproval({ decision_authority: "joint" })).toBe(true);
    expect(canAutoDecide({ decision_authority: "joint" })).toBe(false);
    expect(isHumanOnlyDecision({ decision_authority: "ai" })).toBe(false);
    expect(canAutoDecide({ decision_authority: "ai" })).toBe(true);
  });

  it("pins the recorded decision labels", () => {
    expect(DECISION_LABELS).toEqual({
      approve: "通过",
      reject: "打回",
      escalate: "升级人工",
      recommend_approve: "建议通过",
      recommend_reject: "建议打回",
    });
  });
});

describe("reviewable slice rule", () => {
  it("opens submitted gates and running/submitted decisions, never history", () => {
    expect(isReviewableSlice({ gate: true, status: "submitted" })).toBe(true);
    expect(isReviewableSlice({ gate: true, status: "running" })).toBe(false);
    expect(isReviewableSlice({ kind: "decision", status: "submitted" })).toBe(true);
    expect(isReviewableSlice({ kind: "decision", status: "running" })).toBe(true);
    expect(isReviewableSlice({ kind: "decision", status: "pending" })).toBe(false);
    expect(isReviewableSlice({ gate: true, status: "submitted" }, true)).toBe(false);
  });
});
