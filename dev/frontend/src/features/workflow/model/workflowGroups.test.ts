// @ts-nocheck -- source scan needs node:fs; frontend tsconfig has no @types/node.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import * as workflowViewModel from "./workflowViewModel";
import {
  WAITING_HUMAN_META,
  WAITING_WAKE_META,
  buildWorkflowViewModel,
  displayStepMeta,
  isLoopHeader,
  stepWaitingHuman,
} from "./workflowViewModel";
import { step } from "../../../testUtils";

function viewFromSteps(steps) {
  return buildWorkflowViewModel({ slices: [] }, {
    id: "W1",
    task_id: "T1",
    steps,
  });
}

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
    expect(isLoopHeader(steps[0])).toBe(true);
    expect(isLoopHeader(steps[1])).toBe(false);

    const view = viewFromSteps(steps);
    expect(view.loops).toHaveLength(1);
    expect(view.loops[0].loop_item_id).toBe("deliver");
    expect(view.loops[0].cycles.map((c) => c.title)).toEqual(["c1", "c2"]);
    expect(view.loops[0].cycles[0].slice_count).toBe(2);
    expect(view.loops[0].cycles[0].done_count).toBe(1);
    expect(view.loops[0].total_steps).toBe(3);
    expect(view.loops[0].done_steps).toBe(1);
    expect(view.loops[0].status).toBe("running");
    expect(view.loops[0].current_cycle?.title).toBe("c1");
    expect(view.loops[0].current_progress).toBe("1/2");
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
    const view = viewFromSteps(steps);
    const byId = new Map(view.loops.map((loop) => [loop.loop_item_id, loop]));
    expect(byId.get("deliver")?.depth).toBe(0);
    expect(byId.get("deliver")?.parent_loop_item_id).toBeNull();
    expect(byId.get("deliver.c1.verify")?.depth).toBe(1);
    expect(byId.get("deliver.c1.verify")?.parent_loop_item_id).toBe("deliver");
    // 父 loop 先渲染，嵌套 loop 紧随其后。
    expect(view.loops.map((loop) => loop.loop_item_id)).toEqual([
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
    const view = viewFromSteps(steps);
    expect(view.loops).toHaveLength(1);
    expect(view.loops[0].loop_item_id).toBe("P1");
    expect(view.loops[0].cycles).toHaveLength(1);
    expect(view.loops[0].cycles[0].done_count).toBe(2);
    expect(view.loops[0].cycles[0].title).toBe("切片 a");
    expect(view.loops[0].cycles.map((c) => c.cycle_key)).toEqual(["a"]);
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

  it("distinguishes waiting-human runs from idle wake", () => {
    // Read-model WaitFacts replace the deleted timeline heuristic: a running
    // step with waiting_for_human is waiting; an idle running step is not.
    const waiting = step({
      step_id: "R1", status: "running", waiting_for_human: true,
      waiting_reason: "legacy_mention", waiting_since: "2026-01-01T00:00:00Z",
    });
    expect(stepWaitingHuman(waiting)).toBe(true);
    expect(stepWaitingHuman(step({ step_id: "R1", status: "running" }))).toBe(false);
    expect(stepWaitingHuman(step({ step_id: "R1", status: "pending" }))).toBe(false);
    expect(WAITING_HUMAN_META.label).toBe("等待人工");
  });

  it("removes the legacy timeline wait heuristic from the workflow UI", () => {
    expect("pendingHumanMentions" in workflowViewModel).toBe(false);
    const panel = readFileSync(
      fileURLToPath(new URL("../../tasks/components/taskDetail/TaskWorkflowPanel.tsx",
        import.meta.url)), "utf8");
    const model = readFileSync(
      fileURLToPath(new URL("./workflowViewModel.ts", import.meta.url)), "utf8");
    expect(panel).not.toContain("pendingHumanMentions");
    expect(panel).not.toContain("askedAt");
    expect(panel).toContain("displayStepMeta");
    expect(model).not.toContain("pendingHumanMentions");
    expect(model).not.toContain("HumanWaitEvent");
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
    const phases = viewFromSteps(steps).loops[0].cycles[0].phases;
    expect(phases.map((p) => p.label)).toEqual(["audit", "reproduce", "决策"]);
    expect(phases.map((p) => p.role_slug)).toEqual(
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
    const phases = viewFromSteps(steps).loops[0].cycles[0].phases;
    expect(phases.map((p) => p.label)).toEqual(["执行", "验证", "决策"]);
  });
});
