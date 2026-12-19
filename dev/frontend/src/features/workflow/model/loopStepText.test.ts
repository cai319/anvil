import { describe, expect, it } from "vitest";
import {
  attentionCycleInline,
  buildWorkflowViewModel,
  cycleCurrentText,
  cyclePhaseLabel,
  loopProgressText,
  loopTitleText,
  type WorkflowSlicesModelInput,
} from "./workflowViewModel";

function input(withTitle: boolean): WorkflowSlicesModelInput {
  return {
    workflow_id: "W1",
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      ...(withTitle ? { title: "分片审查与独立复核" } : {}),
      kind: "delivery",
      status: "running",
      cycles: ["C1"],
      body: ["audit-code", "verify"],
      concurrency: "serial",
      slice_count: 2,
      done_count: 1,
    }],
    cycles: [{
      cycle_key: "C1", title: "启动接线", loop_item_id: "L1",
      status: "running", slice_count: 2, done_count: 1,
    }],
    slices: [
      {
        step_id: "s1", slice_id: "s1", title: "审计", role_slug: "dev",
        cycle_key: "C1", loop_item_id: "L1", logical_step_id: "audit-code",
        slice_kind: "loop_slice", slice_index: 0, status: "approved",
      },
      {
        step_id: "s2", slice_id: "s2", title: "复核", role_slug: "qa",
        cycle_key: "C1", loop_item_id: "L1", logical_step_id: "verify",
        slice_kind: "loop_slice", slice_index: 1, status: "running",
      },
    ],
    aggregate_status: "running",
  };
}

describe("loop step text display", () => {
  it("uses the backend loop title and formats progress with explicit terms", () => {
    const view = buildWorkflowViewModel(input(true), null);
    const loop = view.loops[0];
    expect(loop.title).toBe("分片审查与独立复核");
    expect(loopTitleText(loop)).toBe("分片审查与独立复核");
    expect(loopProgressText(loop)).toBe("迭代 0/1 · 块 1/2");
  });

  it("falls back to the workflow loop header title for legacy payloads", () => {
    const view = buildWorkflowViewModel(input(false), {
      steps: [{
        step_id: "L1", title: "分片审查与独立复核",
        slice_kind: "loop_header",
      }],
    } as never);
    expect(view.loops[0].title).toBe("分片审查与独立复核");
    expect(loopTitleText(view.loops[0])).toBe("分片审查与独立复核");
  });

  it("formats current cycle, attention inline, and localized refactor phases", () => {
    const view = buildWorkflowViewModel(input(true), null);
    const loop = view.loops[0];
    const cycle = loop.cycles[0];
    expect(cycleCurrentText(cycle, { phase: "验证", progress: "1/2" }))
      .toBe("启动接线 · 验证（1/2）");
    const active = {
      ...cycle,
      attention_kind: "active" as const,
      phase_label: "验证",
    };
    expect(attentionCycleInline(active, active))
      .toBe("启动接线 · 进行中 · 验证 1/2");
    expect(cyclePhaseLabel("expand")).toBe("扩展");
    expect(cyclePhaseLabel("migrate")).toBe("迁移");
    expect(cyclePhaseLabel("contract")).toBe("收敛");
  });
});
