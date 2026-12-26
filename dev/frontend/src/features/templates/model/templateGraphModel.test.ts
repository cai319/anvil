import { describe, expect, it } from "vitest";
import { addLoop, blankDefinition } from "./editorModel";
import {
  compilePersistedTemplate,
  definitionFromPersistedTemplate,
  isPersistedTemplateRoot,
  normalizeMeepleKey,
} from "./templateGraphModel";

function sampleTree(): Record<string, unknown> {
  return {
    schema_version: 2,
    tags: ["code-review"],
    feedback_rules: ["不得修改被审项目"],
    verification: [
      { cell: "功能路径", method: "独立复核", verifier_meeple: "meeple_verifier" },
    ],
    meeple_slots: [
      { meeple_key: "meeple_lead", label: "审查负责人" },
      { meeple_key: "meeple_auditor", label: "编码审查员" },
      { meeple_key: "meeple_verifier", label: "独立复核" },
    ],
    meeple_role_binding: {
      meeple_lead: "scope-splitter",
      meeple_auditor: "web-game-developer",
      meeple_verifier: "vuln-verifier",
    },
    steps: [
      {
        step_id: "S1", title: "项目盘点与切片计划", kind: "split_plan",
        meeple_slot: "meeple_lead", depends_on: [],
        instructions: "只读盘点", entry: ["简报已确认"], acceptance: ["计划完整"],
        subagent_hint: false,
      },
      {
        step_id: "S2", title: "分片审查与独立复核", kind: "loop",
        split_plan_producer_step_id: "S1", depends_on: ["S1"],
        instructions: "逐片执行", entry: ["拿到计划"], acceptance: ["每片闭环"],
        loop: {
          loop_key: "L1", loop_kind: "delivery",
          body: [
            {
              logical_step_id: "audit-code", kind: "task", title: "编码审查",
              meeple_slot: "meeple_auditor", depends_on: [],
              entry: ["拿到切片"], acceptance: ["完成审查"],
              instructions: "逐行审查", brief_refs: [1],
            },
            {
              logical_step_id: "decide", kind: "decision", title: "本片决策",
              meeple_slot: "meeple_verifier", depends_on: ["audit-code"],
              decision_authority: "ai", risk_level: "normal", reversible: true,
              decision_question: "是否通过？", escalate: ["项目被改动"],
              evidence_required: true, on_reject: ["audit-code"], max_rework: 2,
              reviewer_meeple: "meeple_verifier",
              entry: ["收到复核"], acceptance: ["结论明确"],
            },
          ],
        },
      },
      {
        step_id: "S3", title: "汇总报告", kind: "flat",
        meeple_slot: "meeple_verifier", depends_on: ["S2"],
        verifier_meeple: "meeple_lead", brief_refs: [2],
        entry: [], acceptance: ["报告完整"],
      },
    ],
  };
}

describe("Template/Meeple graph adapter", () => {
  it("recognizes persisted Template/Meeple roots and normalizes slot keys", () => {
    expect(isPersistedTemplateRoot(sampleTree())).toBe(true);
    expect(isPersistedTemplateRoot({ schema_version: 1, role_slots: [], steps: [] })).toBe(false);
    expect(normalizeMeepleKey("role_web_game-dev")).toBe("meeple_web_game_dev");
    expect(normalizeMeepleKey("meeple_lead")).toBe("meeple_lead");
  });

  it("maps Template/Meeple roots into one graph editor definition", () => {
    const { definition, mapping } = definitionFromPersistedTemplate(sampleTree());
    expect(definition.slots.map((slot) => slot.key)).toEqual([
      "meeple_lead", "meeple_auditor", "meeple_verifier",
    ]);
    expect(definition.slots[0].label).toBe("审查负责人");
    expect(mapping).toEqual({
      meeple_lead: "scope-splitter",
      meeple_auditor: "web-game-developer",
      meeple_verifier: "vuln-verifier",
    });
    expect(definition.steps.map((step) => [step.id, step.kind])).toEqual([
      ["S1", "plan_slices"], ["S2", "task"], ["S3", "task"],
    ]);
    const loopStep = definition.steps[1];
    expect(loopStep.meeple_slot).toBe("meeple_auditor");
    expect(loopStep.loop?.entry).toEqual(["拿到计划"]);
    expect(loopStep.loop?.body.map((logical) => logical.id)).toEqual([
      "audit-code", "decide",
    ]);
    expect(loopStep.loop?.body[0].meeple_slot).toBe("meeple_auditor");
    expect(loopStep.loop?.body[1].meeple_slot).toBe("meeple_verifier");
    expect(definition.steps[2].reviewer_meeple).toBeUndefined();
    expect(definition.verification?.[0].verifier_slot).toBe("meeple_verifier");
  });

  it("round-trips graph edits back to a valid Template/Meeple draft", () => {
    const original = sampleTree();
    const { definition, mapping } = definitionFromPersistedTemplate(original);
    definition.steps[0].title = "盘点并冻结基线";
    definition.steps[0].acceptance = ["基线已冻结"];
    definition.steps[2].entry = ["汇总轮次开始"];
    definition.steps[2].gate = true;
    definition.steps[2].reviewer_meeple = "meeple_lead";
    definition.slots[1].label = "代码审查员";
    definition.steps[2].meeple_slot = "meeple_verifier";
    definition.steps[1].loop!.body = definition.steps[1].loop!.body
      .filter((logical) => logical.id === "decide")
      .map((logical) => ({ ...logical, title: "最终分片决策" }));

    const compiled = compilePersistedTemplate(definition, mapping, original, { forDraft: true });
    expect(compiled.schema_version).toBe(2);
    expect(compiled.tags).toEqual(["code-review"]);
    expect(compiled.feedback_rules).toEqual(["不得修改被审项目"]);
    expect(compiled.meeple_role_binding).toEqual(mapping);
    expect((compiled.meeple_slots as Array<{ label: string }>)[1].label).toBe("代码审查员");
    expect((compiled.verification as Array<{ verifier_meeple: string }>)[0].verifier_meeple)
      .toBe("meeple_verifier");

    const [s1, s2, s3] = compiled.steps as Array<Record<string, unknown>>;
    expect(s1.step_id).toBe("S1");
    expect(s1.kind).toBe("split_plan");
    expect(s1.title).toBe("盘点并冻结基线");
    expect(s1.acceptance).toEqual(["基线已冻结"]);
    expect(s1.meeple_slot).toBe("meeple_lead");
    expect(s1.subagent_hint).toBeUndefined();

    expect(s2.kind).toBe("loop");
    expect(s2.split_plan_producer_step_id).toBe("S1");
    expect((s2.loop as Record<string, unknown>).loop_key).toBe("L1");
    expect((s2.loop as Record<string, unknown>).loop_kind).toBe("delivery");
    expect(s2.entry).toEqual(["拿到计划"]);
    expect(s2.acceptance).toEqual(["每片闭环"]);
    const decide = (s2.loop as { body: Array<Record<string, unknown>> }).body[0];
    expect(decide.logical_step_id).toBe("decide");
    expect(decide.title).toBe("最终分片决策");
    expect(decide.meeple_slot).toBe("meeple_verifier");
    expect(decide.decision_question).toBe("是否通过？");
    expect(decide.escalate).toEqual(["项目被改动"]);
    expect(decide.on_reject).toEqual(["audit-code"]);
    expect(decide.max_rework).toBe(2);
    expect(decide.reviewer_meeple).toBe("meeple_verifier");
    expect(decide.depends_on).toEqual(["audit-code"]);

    expect(s3.kind).toBe("flat");
    expect(s3.meeple_slot).toBe("meeple_verifier");
    expect(s3.entry).toEqual(["汇总轮次开始"]);
    expect(s3.gate).toBe(true);
    expect(s3.reviewer_meeple).toBe("meeple_lead");
    expect(s3.verifier_meeple).toBe("meeple_lead");
    expect(s3.brief_refs).toEqual([2]);
  });

  it("keeps task decisions in a draft but never imports them into reusable templates", () => {
    const original = {
      ...sampleTree(),
      quality_review_plan: [{ title: "交付清单", owner_role: "pm", recommendation: "待核实" }],
      quality_review_refs: [{ id: "r1", version: 2 }],
    };
    const { definition, mapping } = definitionFromPersistedTemplate(original);
    const template = compilePersistedTemplate(definition, mapping, original);
    expect(template.quality_review_plan).toBeUndefined();
    expect(template.quality_review_refs).toBeUndefined();
    expect(compilePersistedTemplate(definition, mapping, original, { forDraft: true }))
      .toMatchObject({ quality_review_plan: original.quality_review_plan, quality_review_refs: original.quality_review_refs });
  });

  it("normalizes newly added Meeple slots and keeps templates free of draft bindings", () => {
    const original = sampleTree();
    const { definition, mapping } = definitionFromPersistedTemplate(original);
    definition.slots.push({
      key: "role_sec-tester", label: "安全测试", role: "sec-tester",
      defaultRole: "sec-tester",
    });
    mapping["role_sec-tester"] = "sec-tester";
    definition.steps[0].meeple_slot = "role_sec-tester";

    const draft = compilePersistedTemplate(definition, mapping, original, { forDraft: true });
    expect((draft.meeple_slots as Array<{ meeple_key: string }>).map((s) => s.meeple_key))
      .toContain("meeple_sec_tester");
    expect((draft.steps as Array<Record<string, unknown>>)[0].meeple_slot)
      .toBe("meeple_sec_tester");
    expect((draft.meeple_role_binding as Record<string, string>).meeple_sec_tester)
      .toBe("sec-tester");

    const templateOriginal = { ...sampleTree() };
    delete templateOriginal.meeple_role_binding;
    const template = compilePersistedTemplate(definition, mapping, templateOriginal);
    expect(template.meeple_role_binding).toBeUndefined();
    expect((template.meeple_slots as Array<Record<string, unknown>>)
      .find((slot) => slot.meeple_key === "meeple_sec_tester")?.default_role)
      .toBe("sec-tester");
  });
});

it("reuses canonical slots after a v2 save and reload when adding a second loop", () => {
  const saved = compilePersistedTemplate(addLoop(blankDefinition()), {}, {});
  const { definition, mapping } = definitionFromPersistedTemplate(saved);
  const updated = compilePersistedTemplate(addLoop(definition), mapping, saved);
  const keys = (updated.meeple_slots as { meeple_key: string }[]).map(s => s.meeple_key);
  expect(keys).toEqual(["meeple_executor", "meeple_verifier", "meeple_decider"]);
  const [producer, ...loops] = updated.steps as Record<string, unknown>[];
  expect(loops).toHaveLength(2);
  for (const loop of loops) {
    expect(loop.split_plan_producer_step_id).toBe(producer.step_id);
    expect(loop.depends_on).toEqual([producer.step_id]);
  }
});

it("does not misread concrete loop bodies as v2 slot references", () => {
  expect(isPersistedTemplateRoot({
    steps: [{ id: "review", loop: { body: [{ id: "check", role: "tester" }] } }],
  })).toBe(false);
});
