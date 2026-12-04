import { describe, expect, it } from "vitest";
import type { TemplateValidationIssue, WorkflowTemplateDefinitionV2 } from "../api/client";
import { diffTemplate } from "./templateDiff";
import {
  V2_FORBIDDEN_KEYS,
  addLogicalStep,
  addMeeple,
  addStep,
  blankV2Definition,
  forbiddenV2Fields,
  isV2Definition,
  issueScope,
  itemsToLines,
  linesToItems,
  meepleUsage,
  removeMeeple,
  removeStep,
  setStepKind,
  updateLogicalStep,
  updateStep,
  validateV2Definition,
} from "./v2EditorModel";

/** 构造一个合法 v2 模板：S1 切片计划，S2 循环步骤带两个 Logical Step。 */
function validDefinition(): WorkflowTemplateDefinitionV2 {
  let def = addMeeple(blankV2Definition(), "实现者", "meeple_impl");
  def = addMeeple(def, "验证者", "meeple_verify");
  def = addStep(def, "split_plan");
  def = addStep(def, "loop");
  const [plan, loop] = def.steps;
  def = updateStep(def, plan.step_id, { meeple_slot: "meeple_impl" });
  def = updateStep(def, loop.step_id, {
    split_plan_producer_step_id: plan.step_id,
  });
  def = addLogicalStep(def, loop.step_id);
  def = addLogicalStep(def, loop.step_id);
  const body = def.steps[1].loop!.body;
  def = updateLogicalStep(def, loop.step_id, body[0].logical_step_id, {
    title: "实现",
    meeple_slot: "meeple_impl",
    entry: ["设计已确认"],
    acceptance: ["测试通过"],
  });
  def = updateLogicalStep(def, loop.step_id, body[1].logical_step_id, {
    title: "验证",
    meeple_slot: "meeple_verify",
    depends_on: [body[0].logical_step_id],
  });
  return def;
}

function errors(def: WorkflowTemplateDefinitionV2): TemplateValidationIssue[] {
  return validateV2Definition(def).filter((item) => item.severity === "error");
}

describe("v2 template definition", () => {
  it("creates an empty v2 definition with no Role/cycle fields", () => {
    const def = blankV2Definition();
    expect(isV2Definition(def)).toBe(true);
    expect(def.meeple_slots).toEqual([]);
    expect(def.steps).toEqual([]);
    expect(forbiddenV2Fields(def)).toEqual([]);
  });

  it("keeps forbidden Role/cycle keys out of edited definitions", () => {
    const def = validDefinition();
    expect(forbiddenV2Fields(def)).toEqual([]);
    // 视图模型根本不允许这些字段作为输入。
    expect(V2_FORBIDDEN_KEYS).toEqual(expect.arrayContaining([
      "role_slug", "role_slots", "role", "cycles", "cycle_id",
    ]));
    expect(V2_FORBIDDEN_KEYS).not.toContain("default_role");
  });

  it("accepts default_role on a Meeple slot and rejects concrete Role fields", () => {
    let def = validDefinition();
    def.meeple_slots[0] = { ...def.meeple_slots[0], default_role: "developer" };
    expect(errors(def)).toEqual([]);
    expect(forbiddenV2Fields(def)).toEqual([]);

    def.meeple_slots[0] = { ...def.meeple_slots[0], role: "developer" } as never;
    expect(errors(def).map((item) => item.code)).toContain("forbidden_v2_field");

    let stepDef = validDefinition();
    stepDef.steps[0] = { ...stepDef.steps[0], role: "developer" } as never;
    expect(errors(stepDef).map((item) => item.code)).toContain("forbidden_v2_field");

    let logicalDef = validDefinition();
    const body = logicalDef.steps[1].loop!.body;
    logicalDef.steps[1].loop!.body = [
      { ...body[0], role_slug: "developer" } as never,
      body[1],
    ];
    expect(errors(logicalDef).map((item) => item.code)).toContain("forbidden_v2_field");
  });

  it("creates Meeple and steps with entry/acceptance editing", () => {
    const def = validDefinition();
    expect(def.meeple_slots.map((slot) => slot.meeple_key)).toEqual([
      "meeple_impl", "meeple_verify",
    ]);
    expect(def.steps.map((step) => step.step_id)).toEqual(["S1", "S2"]);
    const loop = def.steps[1];
    expect(loop.loop!.body).toHaveLength(2);
    expect(loop.loop!.body[0].entry).toEqual(["设计已确认"]);
    expect(loop.loop!.body[0].acceptance).toEqual(["测试通过"]);
    expect(errors(def)).toEqual([]);
  });

  it("tracks Meeple usage across steps and Logical Steps", () => {
    const def = validDefinition();
    const usage = meepleUsage(def);
    expect(usage.meeple_impl).toEqual(["S1", "S2.S2_L1"]);
    expect(usage.meeple_verify).toEqual(["S2.S2_L2"]);
  });

  it("removing a Meeple clears references and removing a step drops dependencies", () => {
    let def = validDefinition();
    def = updateStep(def, "S2", { depends_on: ["S1"] });
    def = removeMeeple(def, "meeple_impl");
    expect(def.steps[0].meeple_slot).toBe("");
    expect(def.steps[1].loop!.body[0].meeple_slot).toBe("");
    def = removeStep(def, "S1");
    expect(def.steps.map((step) => step.step_id)).toEqual(["S2"]);
    expect(def.steps[0].depends_on).toEqual([]);
  });

  it("switching away from loop removes the loop definition", () => {
    let def = validDefinition();
    def = setStepKind(def, "S2", "flat");
    expect(def.steps[1].loop).toBeUndefined();
    expect(def.steps[1].split_plan_producer_step_id).toBeUndefined();
  });
});

describe("v2 validation error scope", () => {
  it("identifies the Step that lacks a Meeple", () => {
    let def = addMeeple(blankV2Definition(), "实现者", "meeple_impl");
    def = addStep(def, "flat");
    def = updateStep(def, "S1", { meeple_slot: "" });
    const first = errors(def).find((item) => item.code === "missing_meeple_slot");
    expect(first).toBeDefined();
    expect(issueScope(first!)).toMatchObject({ kind: "step", stepId: "S1", label: "Step S1" });
  });

  it("identifies the Logical Step that lacks a Meeple", () => {
    let def = validDefinition();
    const logicalId = def.steps[1].loop!.body[0].logical_step_id;
    def = updateLogicalStep(def, "S2", logicalId, { meeple_slot: "" });
    const first = errors(def).find((item) => item.code === "missing_meeple_slot");
    expect(first).toBeDefined();
    expect(first!.message).toContain(`Logical Step S2.${logicalId}`);
    expect(issueScope(first!)).toMatchObject({
      kind: "logical",
      stepId: "S2",
      logicalStepId: logicalId,
      label: `Logical Step S2.${logicalId}`,
    });
  });

  it("flags loop bodies outside 2–6 Logical Steps on the loop step", () => {
    let def = validDefinition();
    const logicalId = def.steps[1].loop!.body[0].logical_step_id;
    def = updateLogicalStep(def, "S2", logicalId, { meeple_slot: "meeple_impl" });
    def = {
      ...def,
      steps: def.steps.map((step) => step.step_id === "S2"
        ? { ...step, loop: { ...step.loop!, body: step.loop!.body.slice(0, 1) } }
        : step),
    };
    const first = errors(def).find((item) => item.code === "invalid_loop_body");
    expect(first).toBeDefined();
    expect(issueScope(first!)).toMatchObject({ kind: "step", stepId: "S2", label: "Step S2" });
  });

  it("never emits Role/cycle vocabulary in validation messages", () => {
    const def = blankV2Definition();
    const messages = validateV2Definition(def).map((item) => item.message).join(" ");
    expect(messages).not.toMatch(/role_slug|default_role|cycle/i);
    expect(issueScope({
      severity: "error", code: "x", message: "模板 definition 必须是对象",
    })).toMatchObject({ kind: "template", label: "Template" });
  });
});

describe("v2 template diff", () => {
  it("diffs Meeple/Step/Logical Step without Role or cycle language", () => {
    const before = validDefinition();
    const after = updateStep(before, "S2", { title: "交付（改）" });
    const lines = diffTemplate(
      before as unknown as Parameters<typeof diffTemplate>[0],
      after as unknown as Parameters<typeof diffTemplate>[1],
    );
    const text = lines.map((line) => line.text).join(" ");
    expect(text).toContain("S2");
    expect(text).not.toMatch(/role_slot|role_slug|cycle/i);
  });
});

describe("v2 text helpers", () => {
  it("round-trips entry/acceptance textareas", () => {
    expect(linesToItems(" 一 \n二\n\n")).toEqual(["一", "二"]);
    expect(itemsToLines(["一", "二"])).toBe("一\n二");
    expect(itemsToLines(undefined)).toBe("");
  });
});
