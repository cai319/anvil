import { describe, expect, it } from "vitest";

import {
  ACCEPTANCE_CONSEQUENCE,
  ACCEPTANCE_STEP_TITLE,
  acceptanceNotice,
  decisionApproveLabel,
  decisionCardTitle,
  isAcceptanceStep,
} from "./acceptanceStep";

/**
 * Ticket #292: an ``accepts_task`` step is the task sign-off. The decision
 * card must say so, and passing it closes the task directly (no second
 * task-review gate). Ordinary decision steps keep the existing copy.
 */
describe("acceptance step decision card copy", () => {
  it("labels an accepts_task step as final acceptance", () => {
    expect(isAcceptanceStep({ accepts_task: true })).toBe(true);
    expect(decisionCardTitle({ accepts_task: true })).toBe(ACCEPTANCE_STEP_TITLE);
    expect(ACCEPTANCE_STEP_TITLE).toBe("最终验收（通过即结项）");
    expect(decisionApproveLabel({ accepts_task: true })).toBe("通过并结项");
    expect(acceptanceNotice({ accepts_task: true })).toBe(ACCEPTANCE_CONSEQUENCE);
    expect(ACCEPTANCE_CONSEQUENCE).toContain("通过即结项");
    expect(ACCEPTANCE_CONSEQUENCE).toContain("任务直接完成");
  });

  it("keeps the generic decision copy when the step does not accept the task", () => {
    expect(isAcceptanceStep({ accepts_task: false })).toBe(false);
    expect(decisionCardTitle({ accepts_task: false })).toBe("人工决策");
    expect(decisionApproveLabel({ accepts_task: false })).toBe("批准决策");
    expect(acceptanceNotice({ accepts_task: false })).toBeNull();
  });

  it("treats a missing accepts_task flag as a normal decision step", () => {
    const step = {};
    expect(isAcceptanceStep(step)).toBe(false);
    expect(decisionCardTitle(step)).toBe("人工决策");
    expect(decisionApproveLabel(step)).toBe("批准决策");
    expect(acceptanceNotice(step)).toBeNull();
  });

  it("keeps the same final-acceptance copy under joint authority", () => {
    // The AI recommendation + human approval flow is unchanged; only the
    // human-facing label changes.
    const joint = { accepts_task: true, decision_authority: "joint" };
    expect(decisionCardTitle(joint)).toBe(ACCEPTANCE_STEP_TITLE);
    expect(decisionApproveLabel(joint)).toBe("通过并结项");
  });
});
