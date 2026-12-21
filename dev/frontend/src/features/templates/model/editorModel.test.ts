import { describe, expect, it } from "vitest";
import {
  addLoop,
  blankDefinition,
  compileTemplate,
  definitionFromConcrete,
  usedSlots,
} from "./editorModel";

/** Shape captured from pending draft 5421b6d5 / task c16b4705. */
const concrete = {
  steps: [
    { id: "S1", role: "picky-pm", title: "切片计划", kind: "plan_slices" },
    {
      id: "S2",
      title: "逐切片复审",
      loop: {
        kind: "delivery",
        entry: ["S1 已产出可消费的 cycle 列表"],
        acceptance: ["每个 cycle 的 audit/verify/decide 均有结论"],
        cycles: { from_step: "S1" },
        body: [
          {
            id: "audit", role: "web-game-developer", title: "审查",
            entry: ["基线哈希一致"], acceptance: ["发现模板完整"],
          },
          {
            id: "verify", role: "web-game-designer", title: "复现",
            entry: ["audit 已提交"], acceptance: ["P0/P1 已逐条复现"],
          },
          {
            id: "decide", role: "picky-pm", title: "决策",
            entry: ["verify 已提交"], acceptance: ["切片结论已记录"],
          },
        ],
      },
    },
  ],
};

describe("concrete workflow to v1 template", () => {
  it("keeps a step-level loop body instead of dropping it", () => {
    const { definition } = definitionFromConcrete(concrete);
    const s2 = definition.steps.find((step) => step.id === "S2");
    expect(s2?.loop?.kind).toBe("delivery");
    expect(s2?.loop?.entry).toEqual(["S1 已产出可消费的 cycle 列表"]);
    expect(s2?.loop?.acceptance).toEqual(["每个 cycle 的 audit/verify/decide 均有结论"]);
    expect(s2?.loop?.cycles).toEqual({ from_step: "S1" });
    expect(s2?.loop?.body[0].entry).toEqual(["基线哈希一致"]);
    expect(s2?.loop?.body[0].acceptance).toEqual(["发现模板完整"]);
    expect(s2?.loop?.body.map((logical) => logical.id))
      .toEqual(["audit", "verify", "decide"]);
    expect(s2?.loop?.body.map((logical) => logical.meeple_slot)).toEqual([
      "role_web-game-developer",
      "role_web-game-designer",
      "role_picky-pm",
    ]);
    expect(definition.slots.find((slot) => slot.key === "role_picky-pm")?.label)
      .toBe("Meeple · picky-pm");
  });

  it("counts a verification-only verifier as a used Meeple", () => {
    const definition = {
      schema_version: 1,
      slots: [{ key: "role_tester", label: "Meeple · tester", role: "tester" }],
      steps: [{ id: "S1", title: "执行", meeple_slot: "role_tester" }],
      verification: [{ cell: "功能", method: "跑测试", verifier_slot: "role_tester" }],
    };
    expect(usedSlots(definition)).toContain("role_tester");
  });

  it("round-trips loop body roles through compile", () => {
    const { definition, roleMapping } = definitionFromConcrete(concrete);
    expect(usedSlots(definition)).toContain("role_web-game-developer");
    const tree = compileTemplate(definition, roleMapping) as {
      steps: Array<{
        id: string;
        role?: string;
        loop?: {
          entry?: string[];
          acceptance?: string[];
          body: Array<{ id: string; role?: string; entry?: string[]; acceptance?: string[] }>;
        };
      }>;
    };
    const s2 = tree.steps.find((step) => step.id === "S2");
    expect(s2?.loop?.entry).toEqual(["S1 已产出可消费的 cycle 列表"]);
    expect(s2?.loop?.acceptance).toEqual(["每个 cycle 的 audit/verify/decide 均有结论"]);
    expect(s2?.loop?.body[0].entry).toEqual(["基线哈希一致"]);
    expect(s2?.loop?.body[0].acceptance).toEqual(["发现模板完整"]);
    expect(s2?.loop?.body.map((logical) => logical.role)).toEqual([
      "web-game-developer",
      "web-game-designer",
      "picky-pm",
    ]);
    expect(JSON.stringify(tree)).not.toContain("role_slot");
    expect(JSON.stringify(tree)).not.toContain("meeple_slot");
  });

  it("preserves brief_refs and root deferred when editing a workflow draft", () => {
    const withCoverage = {
      ...concrete,
      deferred: [{ ref: "12", reason: "out of scope" }],
      steps: concrete.steps.map((step) => step.id === "S2"
        ? {
            ...step,
            brief_refs: [4, 9],
            loop: {
              ...step.loop,
              brief_refs: [11],
              body: (step.loop?.body ?? []).map((logical) => ({
                ...logical, brief_refs: [1],
              })),
            },
          }
        : { ...step, brief_refs: [2] }),
    };
    const { definition, roleMapping } = definitionFromConcrete(withCoverage);
    expect(definition.steps[0].brief_refs).toEqual([2]);
    expect(definition.steps[1].brief_refs).toEqual([4, 9]);
    expect(definition.steps[1].loop?.brief_refs).toEqual([11]);
    expect(definition.steps[1].loop?.body[0].brief_refs).toEqual([1]);
    expect(definition.deferred).toEqual([{ ref: "12", reason: "out of scope" }]);

    const tree = compileTemplate(definition, roleMapping) as unknown as {
      steps: Array<{ id: string; brief_refs?: unknown }>;
      deferred?: unknown;
    };
    expect(tree.steps.find((step) => step.id === "S2")?.brief_refs).toEqual([4, 9]);
    expect(tree.deferred).toEqual([{ ref: "12", reason: "out of scope" }]);
  });
});

describe("addLoop", () => {
  it("adds a loop step, not a second split-plan producer", () => {
    const first = addLoop(blankDefinition());
    const second = addLoop(first);
    const producers = second.steps.filter((step) => step.kind === "plan_slices");
    const loops = second.steps.filter((step) => step.loop);
    expect(producers).toHaveLength(1);
    expect(loops).toHaveLength(2);
    expect(loops.every((step) => (step.loop?.body.length || 0) === 6)).toBe(true);
    expect(loops.every((step) => step.kind !== "plan_slices")).toBe(true);
    expect(loops[0].loop?.cycles).toEqual({ from_step: producers[0].id });
    expect(loops[1].loop?.cycles).toEqual({ from_step: producers[0].id });
  });
});
