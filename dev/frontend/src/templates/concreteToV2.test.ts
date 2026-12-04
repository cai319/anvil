import { describe, expect, it } from "vitest";
import type { TemplateStepV2 } from "../api/client";
import { concreteToV2Definition } from "./concreteToV2";
import { validateV2Definition } from "./v2EditorModel";

/**
 * Shape captured from pending draft 5421b6d5 / task c16b4705.
 * The current draft's S5 decision has no declared edges; conversion fills the
 * linear predecessor so the decision kind survives.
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
            subagent_hint: true,
          },
          {
            id: "verify",
            role: "web-game-designer",
            title: "独立复现与误报校验",
            depends_on: ["audit"],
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
    { id: "S3", role: "web-game-developer", title: "全量发现清单冻结", depends_on: ["S2"] },
    { id: "S4", role: "report-collector", title: "交叉对比与第二意见报告", depends_on: ["S3"] },
    { id: "S5", kind: "decision", role: "picky-pm", title: "报告质量与放行复核" },
  ],
};

function byId(steps: TemplateStepV2[]): Record<string, TemplateStepV2> {
  return Object.fromEntries(steps.map((step) => [step.step_id, step]));
}

describe("concreteToV2Definition", () => {
  it("preserves loop body, cycles producer and decisions from the current draft", () => {
    const { definition } = concreteToV2Definition(sampleTree);
    expect(definition.schema_version).toBe(2);
    expect(validateV2Definition(definition)).toEqual([]);

    const slots = Object.fromEntries(
      definition.meeple_slots.map((slot) => [slot.meeple_key, slot]));
    expect(slots.meeple_picky_pm.default_role).toBe("picky-pm");
    expect(slots.meeple_web_game_developer.default_role).toBe("web-game-developer");
    expect(slots.meeple_web_game_designer.default_role).toBe("web-game-designer");
    expect(slots.meeple_report_collector.default_role).toBe("report-collector");
    // 同一 Role 复用同一 Meeple slot。
    expect(definition.meeple_slots.filter(
      (slot) => slot.default_role === "picky-pm")).toHaveLength(1);

    const steps = byId(definition.steps);
    expect(steps.S1.kind).toBe("split_plan");
    expect(steps.S1.meeple_slot).toBe("meeple_picky_pm");
    expect(steps.S2.kind).toBe("loop");
    expect(steps.S2.split_plan_producer_step_id).toBe("S1");
    expect(steps.S2.loop?.body.map((item) => item.logical_step_id)).toEqual([
      "audit", "verify", "decide"]);
    expect(steps.S2.loop?.body.map((item) => item.meeple_slot)).toEqual([
      "meeple_web_game_developer",
      "meeple_web_game_designer",
      "meeple_picky_pm",
    ]);
    expect(steps.S2.loop?.body[0].entry).toEqual(["拿到切片清单"]);
    expect(steps.S2.loop?.body[0].acceptance).toEqual(["每个切片都有审查记录"]);
    expect(steps.S2.loop?.body[0].subagent_hint).toBe(true);
    expect(steps.S5.kind).toBe("decision");
    expect(steps.S5.meeple_slot).toBe("meeple_picky_pm");
    expect(steps.S5.depends_on).toEqual(["S4"]);
    expect(steps.S5.on_reject).toEqual(["S4"]);
  });

  it("round-trips a compiled concrete tree without losing loop/decision/roles", () => {
    const first = concreteToV2Definition(sampleTree).definition;
    // 模拟后端 compile_template_v2 输出的 concrete 形状。
    const compiled = {
      schema_version: 2,
      steps: first.steps.map((step) => {
        if (step.kind === "loop") {
          return {
            id: step.step_id,
            title: step.title,
            depends_on: step.depends_on,
            loop: {
              loop_key: step.loop?.loop_key,
              kind: step.loop?.loop_kind,
              cycles: { from_step: step.split_plan_producer_step_id },
              body: (step.loop?.body || []).map((item) => ({
                id: item.logical_step_id,
                title: item.title,
                role: first.meeple_slots.find(
                  (slot) => slot.meeple_key === item.meeple_slot)?.default_role,
                kind: item.kind,
                entry: item.entry,
                acceptance: item.acceptance,
                depends_on: item.depends_on,
                subagent_hint: item.subagent_hint,
              })),
            },
          };
        }
        return {
          id: step.step_id,
          title: step.title,
          kind: step.kind === "split_plan" ? "plan_slices" : step.kind,
          role: first.meeple_slots.find(
            (slot) => slot.meeple_key === step.meeple_slot)?.default_role,
          entry: step.entry,
          acceptance: step.acceptance,
          depends_on: step.depends_on,
          on_reject: step.on_reject,
        };
      }),
    };
    const second = concreteToV2Definition(compiled).definition;
    const steps = byId(second.steps);
    expect(steps.S2.split_plan_producer_step_id).toBe("S1");
    expect(steps.S2.loop?.body.map((item) => item.meeple_slot)).toEqual(
      first.steps[1].loop?.body.map((item) => item.meeple_slot));
    expect(steps.S5.kind).toBe("decision");
    expect(steps.S5.on_reject).toEqual(["S4"]);
  });

  it("supports multiple split_plan and loop steps (no single-plan limit)", () => {
    const tree = {
      steps: [
        { id: "P1", kind: "plan_slices", role: "dev", title: "切片一" },
        { id: "L1", depends_on: ["P1"], title: "循环一", loop: {
          kind: "delivery", cycles: { from_step: "P1" }, body: [
            { id: "a1", role: "dev", title: "执行一" },
            { id: "a2", role: "tester", title: "验证一", depends_on: ["a1"] },
          ] } },
        { id: "P2", kind: "plan_slices", role: "dev", title: "切片二", depends_on: ["L1"] },
        { id: "L2", depends_on: ["P2"], title: "循环二", loop: {
          kind: "delivery", cycles: { from_step: "P2" }, body: [
            { id: "b1", role: "dev", title: "执行二" },
            { id: "b2", role: "tester", title: "验证二", depends_on: ["b1"] },
          ] } },
      ],
    };
    const { definition } = concreteToV2Definition(tree);
    expect(validateV2Definition(definition)).toEqual([]);
    expect(definition.steps.filter((step) => step.kind === "split_plan")).toHaveLength(2);
    expect(definition.steps.filter((step) => step.kind === "loop")).toHaveLength(2);
  });

  it("preserves gate, reviewer and decision metadata", () => {
    const tree = {
      steps: [
        { id: "S1", role: "dev", title: "实现", reviewer: "tester" },
        { id: "S2", kind: "decision", role: "pm", title: "放行",
          depends_on: ["S1"], on_reject: ["S1"], max_rework: 3,
          decision_authority: "human", risk_level: "high", reversible: true,
          decision_question: "是否放行？",
          decision_options: [{ decision: "approve", label: "放行" }],
          escalate: ["证据不足"], evidence_required: true },
        { id: "S3", role: "dev", title: "人工复核门", depends_on: ["S2"],
          gate: true, reviewer: "tester" },
      ],
    };
    const { definition } = concreteToV2Definition(tree);
    expect(validateV2Definition(definition)).toEqual([]);
    const steps = byId(definition.steps);
    expect(steps.S1.verifier_meeple).toBe("meeple_tester");
    expect(steps.S3.gate).toBe(true);
    expect(steps.S2.kind).toBe("decision");
    expect(steps.S2.decision_authority).toBe("human");
    expect(steps.S2.risk_level).toBe("high");
    expect(steps.S2.decision_question).toBe("是否放行？");
    expect(steps.S2.decision_options?.[0].decision).toBe("approve");
    expect(steps.S2.escalate).toEqual(["证据不足"]);
    expect(steps.S2.evidence_required).toBe(true);
  });

  it("rejects artifact cycles with a clear error instead of downgrading", () => {
    const tree = {
      steps: [
        { id: "S1", kind: "plan_slices", role: "dev" },
        { id: "S2", title: "循环", loop: {
          kind: "delivery", cycles: { artifact: "latest" }, body: [
            { id: "a", role: "dev", title: "a" },
            { id: "b", role: "dev", title: "b", depends_on: ["a"] },
          ] } },
      ],
    };
    expect(() => concreteToV2Definition(tree)).toThrow(/artifact/);
  });

  it("converts a legacy top-level loop into a v2 loop step", () => {
    const tree = {
      steps: [{ id: "P1", kind: "plan_slices", role: "dev", title: "切片计划" }],
      loop: {
        from: "P1",
        execute: { role: "dev", title: "执行" },
        verify: { role: "tester", title: "验证" },
        decide: { role: "pm", title: "决策", max_rework: 2 },
      },
    };
    const { definition } = concreteToV2Definition(tree);
    expect(validateV2Definition(definition)).toEqual([]);
    const loop = definition.steps.find((step) => step.kind === "loop");
    expect(loop?.split_plan_producer_step_id).toBe("P1");
    expect(loop?.loop?.body.map((item) => item.logical_step_id)).toEqual([
      "execute", "verify", "decide"]);
    expect(loop?.loop?.body.at(-1)?.kind).toBe("decision");
  });
});
