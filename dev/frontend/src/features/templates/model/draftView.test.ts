import { describe, expect, it } from "vitest";
import {
  draftStepViews,
  draftSummaryNote,
  meepleBindingRows,
  stepLoopView,
} from "./draftView";

/**
 * Shape captured from pending draft 5421b6d5 / task c16b4705.
 * The loop body is a custom audit/verify/decide sequence, not the legacy
 * six-phase loop, and cycles come from S1's runtime Split Plan.
 */
const sampleTree = {
  steps: [
    { id: "S1", kind: "plan_slices", role: "picky-pm", title: "项目盘点与切片计划" },
    {
      id: "S2",
      title: "逐切片独立复审与复现",
      role: "web-game-developer",
      depends_on: ["S1"],
      loop: {
        kind: "delivery",
        cycles: { from_step: "S1" },
        body: [
          {
            id: "audit",
            role: "web-game-developer",
            title: "独立审查与发现记录",
            entry: ["拿到切片清单"],
            acceptance: ["每个切片都有审查记录"],
          },
          {
            id: "verify",
            role: "web-game-designer",
            title: "独立复现与误报校验",
            entry: ["收到审查记录"],
            acceptance: ["误报已标记"],
          },
          {
            id: "decide",
            role: "picky-pm",
            title: "切片结论决策",
            depends_on: ["verify"],
            entry: ["拿到复现结论"],
            acceptance: ["切片结论明确"],
          },
        ],
      },
    },
    { id: "S3", role: "web-game-developer", title: "全量发现清单冻结" },
    { id: "S4", role: "report-collector", title: "交叉对比与第二意见报告" },
    { id: "S5", kind: "decision", role: "picky-pm", title: "报告质量与放行复核" },
  ],
};

describe("draftStepViews", () => {
  it("keeps every top-level step in the pending draft", () => {
    expect(draftStepViews(sampleTree).map((step) => step.id)).toEqual([
      "S1", "S2", "S3", "S4", "S5",
    ]);
  });

  it("resolves each step's Meeple or concrete role", () => {
    const steps = draftStepViews(sampleTree);
    expect(steps.find((step) => step.id === "S1")?.assignment).toBe("角色 picky-pm");
    expect(steps.find((step) => step.id === "S2")?.assignment).toBe("角色 web-game-developer");
    expect(steps.find((step) => step.id === "S5")?.assignment).toBe("角色 picky-pm");
  });
});

describe("stepLoopView", () => {
  it("renders every logical step in a step-level loop body with its role", () => {
    const loop = stepLoopView(sampleTree.steps[1]);
    expect(loop).not.toBeNull();
    expect(loop!.body.map((step) => step.id)).toEqual(["audit", "verify", "decide"]);
    expect(loop!.body.map((step) => step.title)).toEqual([
      "独立审查与发现记录", "独立复现与误报校验", "切片结论决策",
    ]);
    expect(loop!.body.map((step) => step.assignment)).toEqual([
      "角色 web-game-developer", "角色 web-game-designer", "角色 picky-pm",
    ]);
  });

  it("keeps entry, acceptance and depends_on for each logical step", () => {
    const body = stepLoopView(sampleTree.steps[1])!.body;
    expect(body[0].entry).toEqual(["拿到切片清单"]);
    expect(body[0].acceptance).toEqual(["每个切片都有审查记录"]);
    expect(body[2].dependsOn).toEqual(["verify"]);
  });

  it("labels a Meeple slot as Meeple instead of a role", () => {
    const loop = stepLoopView({
      id: "L1",
      loop: {
        cycles: { artifact: "latest" },
        body: [{ logical_step_id: "review", meeple_slot: "meeple_reviewer", title: "复审" }],
      },
    });
    expect(loop!.body[0].id).toBe("review");
    expect(loop!.body[0].assignment).toBe("Meeple meeple_reviewer");
  });
});

describe("loop cycles source", () => {
  it("shows from_step and explains iterations come from the runtime Split Plan", () => {
    const cycles = stepLoopView(sampleTree.steps[1])!.cycles;
    expect(cycles.kind).toBe("from_step");
    if (cycles.kind !== "from_step") throw new Error("expected from_step");
    expect(cycles.stepId).toBe("S1");
    expect(cycles.label).toContain("S1");
    expect(cycles.note).toContain("运行时");
    expect(cycles.note).toContain("Split Plan");
    expect(cycles.note).toContain("不");
  });

  it("shows an artifact source", () => {
    const cycles = stepLoopView({
      loop: { cycles: { artifact: "latest" }, body: [{ id: "impl" }] },
    })!.cycles;
    expect(cycles.kind).toBe("artifact");
    if (cycles.kind !== "artifact") throw new Error("expected artifact");
    expect(cycles.artifact).toBe("latest");
    expect(cycles.label).toContain("latest");
  });

  it("keeps legacy pre-set cycle specs readable", () => {
    const cycles = stepLoopView({
      loop: {
        cycles: [
          "c1",
          {
            key: "c2",
            title: "第二片",
            delivers: ["报告"],
            acceptance: ["报告通过"],
            blocked_by: ["c1"],
            phase: "execute",
          },
        ],
        body: [{ id: "impl" }],
      },
    })!.cycles;
    expect(cycles.kind).toBe("literal");
    if (cycles.kind !== "literal") throw new Error("expected literal");
    expect(cycles.specs.map((spec) => spec.key)).toEqual(["c1", "c2"]);
    expect(cycles.specs[1].delivers).toEqual(["报告"]);
    expect(cycles.specs[1].phase).toBe("execute");
    expect(cycles.note).toContain("Split Plan");
  });
});

describe("draftSummaryNote", () => {
  it("describes a custom loop body by its actual logical steps", () => {
    expect(stepLoopView(sampleTree.steps[1])!.description).toBe("audit → verify → decide");
    expect(stepLoopView(sampleTree.steps[1])!.description).not.toContain("execute");
  });

  it("does not add legacy six-phase wording when a custom loop body exists", () => {
    expect(draftSummaryNote(sampleTree)).toBeNull();
  });

  it("labels a top-level legacy loop explicitly", () => {
    const note = draftSummaryNote({
      loop: { from: "S1", execute: { role: "dev" } },
      steps: [{ id: "S1", role: "dev", title: "执行" }],
    });
    expect(note).toContain("legacy");
    expect(note).toContain("六阶段");
  });
});

const templateDraftTree = {
  schema_version: 2,
  meeple_slots: [
    { meeple_key: "meeple_impl", label: "实现者" },
    { meeple_key: "meeple_verify", label: "验证者" },
    { meeple_key: "meeple_decide", label: "决策者" },
  ],
  meeple_role_binding: {
    meeple_impl: "developer",
    meeple_verify: "tester",
  },
  steps: [
    {
      step_id: "P1",
      kind: "split_plan",
      title: "切片计划",
      meeple_slot: "meeple_impl",
      entry: ["需求已确认"],
      acceptance: ["切片完整"],
    },
    {
      step_id: "S2",
      kind: "loop",
      title: "交付",
      split_plan_producer_step_id: "P1",
      depends_on: ["P1"],
      loop: {
        loop_key: "L1",
        loop_kind: "delivery",
        body: [
          {
            logical_step_id: "L1_impl",
            kind: "task",
            title: "实现",
            meeple_slot: "meeple_impl",
            entry: ["拿到切片"],
            acceptance: ["实现完成"],
          },
          {
            logical_step_id: "L1_verify",
            kind: "task",
            title: "验证",
            meeple_slot: "meeple_verify",
            depends_on: ["L1_impl"],
            entry: ["实现完成"],
            acceptance: ["验证通过"],
          },
        ],
      },
    },
  ],
};

describe("template v2 Meeple draft view", () => {
  it("shows the Meeple slot with its bound Role projection", () => {
    const steps = draftStepViews(templateDraftTree);
    expect(steps.map((step) => step.id)).toEqual(["P1", "S2"]);
    expect(steps[0].assignment).toBe("Meeple meeple_impl → developer");
    const loop = stepLoopView(templateDraftTree.steps[1], {
      meeple_impl: "developer",
      meeple_verify: "tester",
    });
    expect(loop!.body.map((item) => item.assignment)).toEqual([
      "Meeple meeple_impl → developer",
      "Meeple meeple_verify → tester",
    ]);
    expect(loop!.body.map((item) => item.id)).toEqual(["L1_impl", "L1_verify"]);
  });

  it("reads template loop_kind and split_plan_producer_step_id", () => {
    const loop = stepLoopView(templateDraftTree.steps[1]);
    expect(loop!.kind).toBe("delivery");
    expect(loop!.cycles.kind).toBe("from_step");
    if (loop!.cycles.kind !== "from_step") throw new Error("expected from_step");
    expect(loop!.cycles.stepId).toBe("P1");
  });

  it("lists every template Meeple and its binding for approval review", () => {
    expect(meepleBindingRows(templateDraftTree)).toEqual([
      { meepleKey: "meeple_impl", label: "实现者", roleSlug: "developer" },
      { meepleKey: "meeple_verify", label: "验证者", roleSlug: "tester" },
      { meepleKey: "meeple_decide", label: "决策者", roleSlug: "" },
    ]);
  });
});

describe("legacy cycle sources are read-only in new planning UI", () => {
  it("marks literal and artifact cycle sources as legacy read-only", () => {
    const literal = stepLoopView({
      loop: { cycles: ["c1"], body: [{ id: "impl" }] },
    })!.cycles;
    expect(literal.legacyReadOnly).toBe(true);
    expect(literal.note).toContain("legacy");
    expect(literal.note).toContain("Split Plan");

    const artifact = stepLoopView({
      loop: { cycles: { artifact: "latest" }, body: [{ id: "impl" }] },
    })!.cycles;
    expect(artifact.legacyReadOnly).toBe(true);
    expect(artifact.note).toContain("legacy");

    const fromStep = stepLoopView(sampleTree.steps[1])!.cycles;
    expect(fromStep.legacyReadOnly).toBe(false);
  });
});
