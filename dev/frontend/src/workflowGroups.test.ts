// @ts-nocheck -- source scan needs node:fs; frontend tsconfig has no @types/node.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import * as workflowGroups from "./workflowGroups";
import {
  WAITING_HUMAN_META,
  WAITING_WAKE_META,
  displayStepMeta,
  groupSliceLoops,
  isDynamicStep,
  isLoopHeader,
  loopKeyOf,
  stepWaitingHuman,
  slicePhases,
  summarizeLoops,
} from "./workflowGroups";
import { step } from "./testUtils";

describe("loop-mode rows", () => {
  it("folds body rows into one loop with per-cycle groups", () => {
    const steps = [
      step({ step_id: "deliver", slice_kind: "loop_header", loop_id: "deliver" }),
      step({
        step_id: "deliver.c1.implement", slice_kind: "loop_body",
        loop_id: "deliver", loop_header_id: "deliver", cycle_key: "c1",
        body_step_id: "implement", title: "交付循环 · c1 · 实现",
        status: "approved",
      }),
      step({
        step_id: "deliver.c1.test", slice_kind: "loop_body",
        loop_id: "deliver", cycle_key: "c1", body_step_id: "test",
        title: "交付循环 · c1 · 验证", status: "running",
      }),
      step({
        step_id: "deliver.c2.implement", slice_kind: "loop_body",
        loop_id: "deliver", cycle_key: "c2", body_step_id: "implement",
        title: "交付循环 · c2 · 实现",
      }),
    ];

    // header 是聚合节点，不折叠成动态块；body 属于循环。
    expect(isDynamicStep(steps[0])).toBe(false);
    expect(isDynamicStep(steps[1])).toBe(true);
    expect(loopKeyOf(steps[1])).toBe("deliver");

    const loops = summarizeLoops(steps);
    expect(loops).toHaveLength(1);
    expect(loops[0].sourceStepId).toBe("deliver");
    expect(loops[0].groups.map((g) => g.title)).toEqual(["c1", "c2"]);
    expect(loops[0].groups[0].total).toBe(2);
    expect(loops[0].groups[0].done).toBe(1);
    expect(loops[0].totalSteps).toBe(3);
    expect(loops[0].doneSteps).toBe(1);
    expect(loops[0].status).toBe("running");
    expect(loops[0].currentGroup?.title).toBe("c1");
    expect(loops[0].currentProgress).toBe("1/2");
  });

  it("nests a loop under its parent loop header", () => {
    const steps = [
      step({ step_id: "deliver", slice_kind: "loop_header", loop_id: "deliver" }),
      step({
        step_id: "deliver.c1.implement", slice_kind: "loop_body",
        loop_id: "deliver", loop_header_id: "deliver", cycle_key: "c1",
        body_step_id: "implement", title: "交付循环 · c1 · 实现",
      }),
      step({
        step_id: "deliver.c1.verify", slice_kind: "loop_header",
        loop_id: "deliver.c1.verify", parent_slice_id: "deliver",
        cycle_key: "c1", body_step_id: "verify",
      }),
      step({
        step_id: "deliver.c1.verify.m1.check", slice_kind: "loop_body",
        loop_id: "deliver.c1.verify", loop_header_id: "deliver.c1.verify",
        parent_slice_id: "deliver.c1.verify", cycle_key: "m1",
        body_step_id: "check", title: "验证循环 · m1 · 检查",
      }),
    ];
    const loops = summarizeLoops(steps);
    const byId = new Map(loops.map((loop) => [loop.sourceStepId, loop]));
    expect(byId.get("deliver")?.depth).toBe(0);
    expect(byId.get("deliver")?.parentSourceStepId).toBeNull();
    expect(byId.get("deliver.c1.verify")?.depth).toBe(1);
    expect(byId.get("deliver.c1.verify")?.parentSourceStepId).toBe("deliver");
    // 父 loop 先渲染，嵌套 loop 紧随其后。
    expect(loops.map((loop) => loop.sourceStepId)).toEqual([
      "deliver", "deliver.c1.verify",
    ]);
  });

  it("keeps legacy source_step_id grouping", () => {
    const steps = [
      step({ step_id: "P1.a.execute", source_step_id: "P1", cycle_key: "a",
        status: "approved", title: "切片 a · 执行" }),
      step({ step_id: "P1.a.verify", source_step_id: "P1", cycle_key: "a",
        status: "approved", title: "切片 a · 验证" }),
    ];
    const loops = summarizeLoops(steps);
    expect(loops).toHaveLength(1);
    expect(loops[0].sourceStepId).toBe("P1");
    expect(loops[0].groups).toHaveLength(1);
    expect(loops[0].groups[0].done).toBe(2);
    expect(loops[0].groups[0].title).toBe("切片 a");

    const groups = groupSliceLoops(steps);
    expect(groups.map((g) => g.key)).toEqual(["P1::a"]);
  });

  it("reads waiting-human state from the read model field", () => {
    const waiting = step({
      step_id: "R1", status: "running", waiting_for_human: true,
      waiting_reason: "legacy_mention", waiting_since: "2026-01-01T00:00:00Z",
    });
    expect(stepWaitingHuman(waiting)).toBe(true);
    expect(stepWaitingHuman(step({ step_id: "R1", status: "running" }))).toBe(false);
    expect(stepWaitingHuman(null)).toBe(false);
    // Submitted gate/decision steps can wait on a human too; the read model
    // decides, not the local step status.
    expect(stepWaitingHuman(step({
      step_id: "S1", status: "submitted", waiting_for_human: true,
    }))).toBe(true);
    expect(WAITING_HUMAN_META.label).toBe("等待人工");
  });

  it("gives waiting-human display precedence over wake and status", () => {
    const waiting = step({
      step_id: "R1", status: "running", waiting_for_human: true,
    });
    expect(displayStepMeta(waiting, new Set(["R1"]))).toBe(WAITING_HUMAN_META);
    expect(displayStepMeta(
      step({ step_id: "R2", status: "running" }), new Set(["R2"]),
    )).toBe(WAITING_WAKE_META);
  });

  it("removes the legacy timeline wait heuristic from the workflow UI", () => {
    expect("pendingHumanMentions" in workflowGroups).toBe(false);
    const panel = readFileSync(
      fileURLToPath(new URL("./pages/taskDetail/TaskWorkflowPanel.tsx",
        import.meta.url)), "utf8");
    const groups = readFileSync(
      fileURLToPath(new URL("./workflowGroups.ts", import.meta.url)), "utf8");
    expect(panel).not.toContain("pendingHumanMentions");
    expect(panel).not.toContain("askedAt");
    expect(panel).toContain("displayStepMeta");
    expect(groups).not.toContain("pendingHumanMentions");
    expect(groups).not.toContain("HumanWaitEvent");
  });

  it("detects loop headers for exclusion from counts and lists", () => {
    expect(isLoopHeader(step({ step_id: "deliver", slice_kind: "loop_header" }))).toBe(true);
    expect(isLoopHeader(step({
      step_id: "deliver.c1.implement", slice_kind: "loop_body",
    }))).toBe(false);
    expect(isLoopHeader(step({ step_id: "plain" }))).toBe(false);
  });
});


describe("slicePhases", () => {
  it("keeps custom body steps as separate phases with their own roles", () => {
    const steps = [
      step({
        step_id: "S2.c1.audit", slice_kind: "loop_body",
        loop_id: "S2", cycle_key: "c1", body_step_id: "audit",
        role_slug: "sec-tester", status: "approved",
      }),
      step({
        step_id: "S2.c1.reproduce", slice_kind: "loop_body",
        loop_id: "S2", cycle_key: "c1", body_step_id: "reproduce",
        role_slug: "vuln-verifier", status: "running",
      }),
      step({
        step_id: "S2.c1.decide", slice_kind: "loop_body",
        loop_id: "S2", cycle_key: "c1", body_step_id: "decide",
        role_slug: "picky-pm", status: "pending",
      }),
    ];
    const group = groupSliceLoops(steps)[0];
    const phases = slicePhases(group);
    expect(phases.map((p) => p.label)).toEqual(["audit", "reproduce", "决策"]);
    expect(phases.map((p) => p.roleSlug)).toEqual(
      ["sec-tester", "vuln-verifier", "picky-pm"]);
    expect(phases.map((p) => p.total)).toEqual([1, 1, 1]);
  });

  it("still aggregates the legacy execute/verify/fix/verify2 shape", () => {
    const steps = [
      step({ step_id: "L1.c1.execute", slice_kind: "loop_body",
             loop_id: "L1", cycle_key: "c1", role_slug: "dev" }),
      step({ step_id: "L1.c1.verify", slice_kind: "loop_body",
             loop_id: "L1", cycle_key: "c1", role_slug: "qa" }),
      step({ step_id: "L1.c1.decide", slice_kind: "loop_body",
             loop_id: "L1", cycle_key: "c1", role_slug: "pm" }),
    ];
    const phases = slicePhases(groupSliceLoops(steps)[0]);
    expect(phases.map((p) => p.label)).toEqual(["执行", "验证", "决策"]);
  });
});
