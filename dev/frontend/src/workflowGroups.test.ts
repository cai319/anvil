import { describe, expect, it } from "vitest";
import type { WorkflowStep } from "./api/client";
import {
  WAITING_HUMAN_META,
  groupSliceLoops,
  isDynamicStep,
  isLoopHeader,
  loopKeyOf,
  pendingHumanMentions,
  stepWaitingHuman,
  summarizeLoops,
  type HumanWaitEvent,
} from "./workflowGroups";

function step(o: Partial<WorkflowStep> & { step_id: string }): WorkflowStep {
  return {
    status: "pending",
    title: o.step_id,
    depends_on: [],
    acceptance: [],
    ...o,
  } as unknown as WorkflowStep;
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

  it("distinguishes waiting-human runs from idle wake", () => {
    const running = step({ step_id: "R1", status: "running" });
    expect(stepWaitingHuman(running, new Set(["R1"]))).toBe(true);
    expect(stepWaitingHuman(running, new Set())).toBe(false);
    expect(stepWaitingHuman(step({ step_id: "R1" }), new Set(["R1"]))).toBe(false);
    expect(WAITING_HUMAN_META.label).toBe("等待人工");
  });

  it("keeps a pending @human until that role is answered", () => {
    const events: HumanWaitEvent[] = [
      { kind: "mention", role: "developer", ts: "2026-01-01T01:00:00Z",
        payload: { target: "human", message: "A/B/C?" } },
      { kind: "mention", role: "picky-pm", ts: "2026-01-01T01:01:00Z",
        payload: { target: "human", message: "restart?" } },
      { kind: "mention", role: "human", ts: "2026-01-01T01:02:00Z",
        payload: { target: "picky-pm", message: "done" } },
      { kind: "mention", role: "picky-pm", ts: "2026-01-01T01:03:00Z",
        payload: { target: "developer", message: "review done" } },
    ];
    const pending = pendingHumanMentions(events);
    expect(pending.get("developer")).toBe("2026-01-01T01:00:00Z");
    expect(pending.has("picky-pm")).toBe(false);
    // 人类评论清掉全部；角色之间的 mention 不清。
    expect(pendingHumanMentions([
      ...events,
      { kind: "comment", role: "human", ts: "2026-01-01T01:04:00Z" },
    ]).size).toBe(0);
  });

  it("detects loop headers for exclusion from counts and lists", () => {
    expect(isLoopHeader(step({ step_id: "deliver", slice_kind: "loop_header" }))).toBe(true);
    expect(isLoopHeader(step({
      step_id: "deliver.c1.implement", slice_kind: "loop_body",
    }))).toBe(false);
    expect(isLoopHeader(step({ step_id: "plain" }))).toBe(false);
  });
});
