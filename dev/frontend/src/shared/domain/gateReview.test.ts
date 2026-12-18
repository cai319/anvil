import { describe, expect, it } from "vitest";
import {
  buildGateSubmission,
  gateInitialReworkTargets,
  gateReworkChoices,
  initialManualVerdicts,
  validateGateSubmission,
} from "./gateReview";

function baseInput(overrides: Partial<Parameters<typeof buildGateSubmission>[0]> = {}) {
  return {
    approve: true,
    feedback: "",
    overrideReason: "",
    isDecision: false,
    authority: "human" as const,
    stale: false,
    acknowledgeStale: false,
    packetId: "pkt-1",
    reworkTargets: ["s1"],
    manualItems: [],
    manualVerdicts: {},
    ...overrides,
  };
}

describe("validateGateSubmission", () => {
  it("requires written feedback when rejecting", () => {
    expect(validateGateSubmission(baseInput({ approve: false, feedback: "   " })))
      .toBe("打回必须填写具体原因与修改要求");
    expect(validateGateSubmission(baseInput({ approve: false, feedback: "改这里" })))
      .toBeNull();
  });

  it("requires an override reason when a human overrides an AI decision", () => {
    expect(validateGateSubmission(baseInput({
      isDecision: true, authority: "ai", overrideReason: "",
    }))).toBe("人工覆盖 AI 决策时必须填写覆盖理由");
    expect(validateGateSubmission(baseInput({
      isDecision: true, authority: "ai", overrideReason: "证据不足",
    }))).toBeNull();
    // Non-AI authority does not need an override reason.
    expect(validateGateSubmission(baseInput({
      isDecision: true, authority: "human",
    }))).toBeNull();
  });

  it("requires acknowledging stale evidence before approving", () => {
    expect(validateGateSubmission(baseInput({ stale: true })))
      .toBe("本步骤证据已过期：请附新鲜证据（decide/escalate）或勾选确认接受");
    expect(validateGateSubmission(baseInput({ stale: true, acknowledgeStale: true })))
      .toBeNull();
    // Rejecting stale evidence is allowed without acknowledgement.
    expect(validateGateSubmission(baseInput({ approve: false, feedback: "重做", stale: true })))
      .toBeNull();
  });

  it("requires every manual acceptance item to have a verdict for decisions", () => {
    const input = baseInput({
      isDecision: true,
      manualItems: [{ id: "m1" }, { id: "m2" }],
      manualVerdicts: {
        m1: { status: "met", evidence_refs: "" },
        m2: { status: "", evidence_refs: "" },
      },
    });
    expect(validateGateSubmission(input))
      .toBe("manual 验收项必须逐项判定后才能通过（met / unmet / n.a.）");
    expect(validateGateSubmission({
      ...input,
      manualVerdicts: {
        m1: { status: "met", evidence_refs: "" },
        m2: { status: "unmet", evidence_refs: "log.txt" },
      },
    })).toBeNull();
  });
});

describe("buildGateSubmission", () => {
  it("omits empty optional fields and sends rework targets only on reject", () => {
    expect(buildGateSubmission(baseInput({
      approve: false, feedback: "  需要补测  ", reworkTargets: ["s1", "s2"],
    }))).toEqual({
      approve: false,
      feedback: "需要补测",
      packet_id: "pkt-1",
      rework_targets: ["s1", "s2"],
      override_reason: undefined,
      acknowledge_stale: false,
      verdicts: undefined,
    });
  });

  it("builds manual verdicts with comma-split evidence refs", () => {
    const body = buildGateSubmission(baseInput({
      isDecision: true,
      manualItems: [{ id: "m1" }, { id: "m2" }],
      manualVerdicts: {
        m1: { status: "met", evidence_refs: "a.log, b.txt , " },
        m2: { status: "n.a.", evidence_refs: "" },
      },
    }));
    expect(body.verdicts).toEqual([
      { id: "m1", status: "met", evidence_refs: ["a.log", "b.txt"] },
      { id: "m2", status: "n.a.", evidence_refs: [] },
    ]);
    expect(body.rework_targets).toBeUndefined();
  });

  it("keeps no verdicts for non-decision gates", () => {
    expect(buildGateSubmission(baseInput({
      manualItems: [{ id: "m1" }],
      manualVerdicts: { m1: { status: "met", evidence_refs: "" } },
    })).verdicts).toBeUndefined();
  });
});

describe("rework choices and manual verdict seeds", () => {
  it("offers on_reject closure for decisions, current step + dependencies otherwise", () => {
    const decisionStep = { step_id: "decide", on_reject: ["fix", "verify"], depends_on: ["exec"] };
    expect(gateReworkChoices(decisionStep, true)).toEqual(["fix", "verify"]);
    expect(gateReworkChoices(decisionStep, false)).toEqual(["decide", "exec"]);
    expect(gateReworkChoices(null, false)).toEqual([]);
  });

  it("defaults rejection targets to current step and the full decision closure", () => {
    expect(gateInitialReworkTargets({ step_id: "decide", on_reject: ["fix"] }, true))
      .toEqual(["decide", "fix"]);
    expect(gateInitialReworkTargets({ step_id: "gate", depends_on: ["exec"] }, false))
      .toEqual(["gate"]);
    expect(gateInitialReworkTargets(null, false)).toEqual([]);
  });

  it("seeds manual verdicts from existing acceptance rows", () => {
    expect(initialManualVerdicts([
      { id: "m1", status: "met", evidence_refs: ["a.log", "b.log"] },
      { id: "m2", status: "unknown", evidence_refs: [] },
      { id: undefined, status: "met", evidence_refs: [] },
    ])).toEqual({
      m1: { status: "met", evidence_refs: "a.log, b.log" },
      m2: { status: "", evidence_refs: "" },
    });
  });
});
