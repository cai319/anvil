import { describe, expect, it } from "vitest";
import { step } from "../../../testUtils";
import {
  aggregateRemediations,
  buildWorkflowViewModel,
  hasRemediationFields,
  normalizeRemediations,
  remediationActive,
  remediationStrategyLabel,
} from "./workflowViewModel";

function evidenceRemediation(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    evidence_remediation_count: 1,
    evidence_remediation_in_progress: true,
    evidence_remediation_round: 1,
    evidence_remediation_strategy: "evidence_remediation",
    evidence_remediation_next_at: null,
    evidence_remediation_target_slice_ids: ["A", "B"],
    ...overrides,
  };
}

function contextRemediation(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    context_remediation_count: 1,
    context_remediation_in_progress: true,
    context_remediation_round: 1,
    context_remediation_strategy: "context_remediation",
    context_remediation_next_at: null,
    context_remediation_target_slice_ids: ["C"],
    ...overrides,
  };
}

describe("automatic remediation display model (#508)", () => {
  it("labels in-progress evidence remediation with round, strategy and target slices", () => {
    const views = normalizeRemediations(evidenceRemediation({
      evidence_remediation_count: 2,
      evidence_remediation_round: 2,
      evidence_remediation_strategy: "evidence_remediation_expanded",
    }));
    expect(views).toHaveLength(1);
    expect(views[0]).toMatchObject({
      kind: "evidence",
      status: "in_progress",
      in_progress: true,
      count: 2,
      round: 2,
      strategy: "evidence_remediation_expanded",
      next_at: null,
      target_slice_ids: ["A", "B"],
      label: "自动补齐证据中（第 2 轮）",
    });
    expect(views[0].detail).toContain("目标 Slice：A、B");
    expect(views[0].detail).toContain("evidence_remediation_expanded");
    expect(views[0].detail).toContain("L2");
    expect(views[0].title).toContain("自动补齐证据中（第 2 轮）");
    expect(views[0].title).toContain("目标 Slice：A、B");
  });

  it("treats a persisted backoff schedule as 已安排自动重试 with next retry time", () => {
    const nextAt = "2026-12-19T10:05:00Z";
    const views = normalizeRemediations(evidenceRemediation({
      evidence_remediation_count: 3,
      evidence_remediation_round: 3,
      evidence_remediation_strategy: "evidence_remediation_backoff",
      evidence_remediation_next_at: nextAt,
      evidence_remediation_target_slice_ids: ["A"],
    }));
    expect(views[0]).toMatchObject({
      status: "scheduled",
      in_progress: true,
      next_at: nextAt,
      target_slice_ids: ["A"],
      label: "已安排自动重试",
    });
    expect(views[0].detail).toContain("第 3 轮");
    expect(views[0].detail).toContain(`下次重试：${nextAt}`);
    expect(views[0].detail).toContain("目标 Slice：A");
    expect(views[0].detail).toContain("L3");
    expect(views[0].label).not.toContain("自动补齐证据中");
  });

  it("distinguishes completed and paused remediation states", () => {
    const completed = normalizeRemediations(evidenceRemediation({
      evidence_remediation_count: 2,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 2,
      evidence_remediation_next_at: null,
    }));
    expect(completed[0]).toMatchObject({
      status: "completed",
      label: "自动补齐已完成",
    });
    expect(completed[0].detail).toContain("共 2 轮");
    expect(completed[0].detail).toContain("目标 Slice：A、B");

    const paused = normalizeRemediations(evidenceRemediation({
      evidence_remediation_count: 2,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 2,
      evidence_remediation_strategy: "evidence_remediation_backoff",
      evidence_remediation_next_at: "2026-12-19T11:00:00Z",
    }));
    expect(paused[0]).toMatchObject({
      status: "paused",
      label: "自动重试已暂停",
    });
    expect(paused[0].detail).toContain("原计划重试：2026-12-19T11:00:00Z");
    expect(paused[0].label).not.toContain("自动补齐证据中");
  });

  it("returns no remediation state when all fields are at their defaults", () => {
    expect(normalizeRemediations({
      evidence_remediation_count: 0,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 0,
      evidence_remediation_strategy: null,
      evidence_remediation_next_at: null,
      evidence_remediation_target_slice_ids: [],
    })).toEqual([]);
    expect(normalizeRemediations(null)).toEqual([]);
    expect(normalizeRemediations({})).toEqual([]);
  });

  it("surfaces context remediation separately from evidence remediation", () => {
    const views = normalizeRemediations({
      ...evidenceRemediation({ evidence_remediation_in_progress: false, evidence_remediation_count: 0 }),
      ...contextRemediation({
        context_remediation_count: 2,
        context_remediation_round: 2,
        context_remediation_strategy: "context_remediation_backoff",
        context_remediation_next_at: "2026-12-19T12:00:00Z",
        context_remediation_target_slice_ids: ["C", "D"],
      }),
    });
    expect(views).toHaveLength(1);
    expect(views[0]).toMatchObject({
      kind: "context",
      status: "scheduled",
      label: "已安排自动重试",
    });
    expect(views[0].detail).toContain("目标 Slice：C、D");
    expect(views[0].detail).toContain("L3");

    const active = normalizeRemediations(contextRemediation({
      context_remediation_round: 1,
    }));
    expect(active[0].label).toBe("自动补齐上下文中（第 1 轮）");
    expect(active[0].detail).toContain("context_remediation");

    const both = normalizeRemediations({
      ...evidenceRemediation({ evidence_remediation_round: 2 }),
      ...contextRemediation({ context_remediation_round: 1 }),
    });
    expect(both.map((view) => view.kind)).toEqual(["evidence", "context"]);
  });

  it("maps strategy names to readable escalation labels", () => {
    expect(remediationStrategyLabel("evidence_remediation")).toContain("L1");
    expect(remediationStrategyLabel("evidence_remediation_expanded")).toContain("L2");
    expect(remediationStrategyLabel("evidence_remediation_backoff")).toContain("L3");
    expect(remediationStrategyLabel("context_remediation_expanded")).toContain("L2");
    expect(remediationStrategyLabel("mixed_remediation")).toContain("L1");
    expect(remediationStrategyLabel(null)).toBe("");
  });

  it("keeps remediation fields on slices, and derives cycle/loop/workflow aggregates", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W1",
      task_id: "T1",
      loops: [{
        loop_item_id: "L1",
        cycles: ["c1"],
        body: ["implement", "verify"],
        concurrency: "serial",
      }],
      cycles: [{
        cycle_key: "c1",
        title: "认证",
        loop_item_id: "L1",
        status: "pending",
        slice_count: 2,
        done_count: 0,
      }],
      slices: [
        {
          step_id: "L1.c1.implement",
          title: "实现",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "implement",
          slice_kind: "loop_body",
          status: "pending",
          ...evidenceRemediation({
            evidence_remediation_count: 1,
            evidence_remediation_round: 1,
            evidence_remediation_next_at: "2026-12-19T10:10:00Z",
            evidence_remediation_target_slice_ids: ["A"],
          }),
        },
        {
          step_id: "L1.c1.verify",
          title: "验证",
          cycle_key: "c1",
          loop_item_id: "L1",
          logical_step_id: "verify",
          slice_kind: "loop_body",
          status: "failed",
          ...evidenceRemediation({
            evidence_remediation_count: 3,
            evidence_remediation_round: 3,
            evidence_remediation_strategy: "evidence_remediation_backoff",
            evidence_remediation_next_at: "2026-12-19T10:00:00Z",
            evidence_remediation_target_slice_ids: ["B"],
          }),
        },
      ],
      done_count: 0,
      total_count: 2,
      aggregate_status: "pending",
    }, null);

    const [implement, verify] = view.slices;
    expect(implement.evidence_remediation?.label).toBe("已安排自动重试");
    expect(implement.context_remediation).toBeNull();
    expect(implement.rework_round).toBe(0);
    expect(implement.rework_in_progress).toBe(false);
    expect(verify.evidence_remediation?.detail).toContain("目标 Slice：B");
    expect(remediationActive(implement)).toBe(true);
    expect(remediationActive(view.slices[0])).toBe(true);

    const cycle = view.loops[0].cycles[0];
    expect(cycle.evidence_remediation?.round).toBe(3);
    expect(cycle.evidence_remediation?.count).toBe(3);
    expect(cycle.evidence_remediation?.next_at).toBe("2026-12-19T10:00:00Z");
    expect(cycle.evidence_remediation?.target_slice_ids).toEqual(["A", "B"]);
    expect(cycle.evidence_remediation?.label).toBe("已安排自动重试");
    expect(cycle.rework_round).toBe(0);
    expect(cycle.rework_in_progress).toBe(false);

    const loop = view.loops[0];
    expect(loop.evidence_remediation?.label).toBe("已安排自动重试");
    expect(loop.evidence_remediation?.next_at).toBe("2026-12-19T10:00:00Z");
    expect(loop.rework_round).toBe(0);
    expect(loop.rework_in_progress_count).toBe(0);

    expect(view.evidence_remediation?.label).toBe("已安排自动重试");
    expect(view.evidence_remediation?.target_slice_ids).toEqual(["A", "B"]);
    expect(view.context_remediation).toBeNull();
    expect(view.rework_in_progress_count).toBe(0);
  });

  it("prefers explicit aggregate fields from Cycle/Loop/Workflow payloads", () => {
    const view = buildWorkflowViewModel({
      workflow_id: "W2",
      task_id: "T2",
      ...evidenceRemediation({
        evidence_remediation_count: 5,
        evidence_remediation_round: 5,
        evidence_remediation_strategy: "evidence_remediation_backoff",
        evidence_remediation_next_at: "2026-12-19T13:00:00Z",
        evidence_remediation_target_slice_ids: ["Z"],
      }),
      loops: [{
        loop_item_id: "L1",
        cycles: ["c1"],
        concurrency: "serial",
        ...evidenceRemediation({
          evidence_remediation_count: 4,
          evidence_remediation_round: 4,
          evidence_remediation_target_slice_ids: ["Y"],
        }),
      }],
      cycles: [{
        cycle_key: "c1",
        loop_item_id: "L1",
        status: "pending",
        ...evidenceRemediation({
          evidence_remediation_count: 3,
          evidence_remediation_round: 3,
          evidence_remediation_target_slice_ids: ["X"],
        }),
      }],
      slices: [{
        step_id: "S1",
        cycle_key: "c1",
        loop_item_id: "L1",
        status: "pending",
        ...evidenceRemediation({
          evidence_remediation_count: 1,
          evidence_remediation_round: 1,
          evidence_remediation_target_slice_ids: ["A"],
        }),
      }],
    }, null);
    expect(view.loops[0].evidence_remediation?.round).toBe(4);
    expect(view.loops[0].evidence_remediation?.target_slice_ids).toEqual(["Y"]);
    expect(view.loops[0].cycles[0].evidence_remediation?.round).toBe(3);
    expect(view.loops[0].cycles[0].evidence_remediation?.target_slice_ids).toEqual(["X"]);
    expect(view.evidence_remediation?.round).toBe(5);
    expect(view.evidence_remediation?.target_slice_ids).toEqual(["Z"]);
  });

  it("aggregates completion state and detects raw remediation fields", () => {
    const completed = {
      evidence_remediation: normalizeRemediations(evidenceRemediation({
        evidence_remediation_in_progress: false,
        evidence_remediation_count: 2,
        evidence_remediation_round: 2,
        evidence_remediation_next_at: null,
      }))[0],
      context_remediation: null,
    };
    const active = {
      evidence_remediation: normalizeRemediations(evidenceRemediation({
        evidence_remediation_count: 1,
        evidence_remediation_round: 1,
        evidence_remediation_target_slice_ids: ["A"],
      }))[0],
      context_remediation: null,
    };
    const aggregated = aggregateRemediations([completed, active]);
    expect(aggregated).toHaveLength(1);
    expect(aggregated[0]).toMatchObject({
      status: "in_progress",
      in_progress: true,
      count: 2,
      round: 2,
      target_slice_ids: ["A", "B"],
      label: "自动补齐证据中（第 2 轮）",
    });

    expect(hasRemediationFields({ evidence_remediation_count: 0 })).toBe(true);
    expect(hasRemediationFields({ step_id: "S1" })).toBe(false);
  });

  it("carries remediation fields into the execution board read model", () => {
    const view = buildWorkflowViewModel(null, null, {
      cycles: {
        workflow_id: "W4",
        cycles: [{
          cycle_id: "cyc_1",
          cycle_key: "c1",
          loop_item_id: "L1",
          status: "pending",
          slice_count: 1,
          done_count: 0,
          ...evidenceRemediation({
            evidence_remediation_count: 2,
            evidence_remediation_round: 2,
            evidence_remediation_next_at: "2026-12-19T10:00:00Z",
            evidence_remediation_target_slice_ids: ["A"],
          }),
        }],
        loops: [{
          loop_item_id: "L1",
          status: "pending",
          ...evidenceRemediation({
            evidence_remediation_round: 2,
            evidence_remediation_target_slice_ids: ["A"],
          }),
        }],
        total: 1,
      },
      slices: {
        workflow_id: "W4",
        slices: [{
          slice_id: "sl_verify",
          step_id: "L1.c1.verify",
          logical_step_id: "verify",
          cycle_id: "cyc_1",
          cycle_key: "c1",
          loop_item_id: "L1",
          status: "failed",
          ...contextRemediation({
            context_remediation_count: 1,
            context_remediation_round: 1,
            context_remediation_next_at: "2026-12-19T10:00:00Z",
            context_remediation_target_slice_ids: ["C"],
          }),
        }],
        total: 1,
      },
    });
    const cycle = view.execution.cycles[0];
    expect(cycle.remediations[0]).toMatchObject({
      kind: "evidence",
      label: "已安排自动重试",
      target_slice_ids: ["A"],
    });
    expect(cycle.slices[0].remediations[0]).toMatchObject({
      kind: "context",
      label: "已安排自动重试",
      target_slice_ids: ["C"],
    });
    expect(view.execution.loops[0].remediations[0]).toMatchObject({
      kind: "evidence",
      label: "自动补齐证据中（第 2 轮）",
    });
  });

  it("enriches execution board rows from the primary slices read model when missing", () => {
    const primarySlices = {
      workflow_id: "W5",
      task_id: "T5",
      slices: [{
        step_id: "S1",
        status: "failed",
        ...evidenceRemediation({
          evidence_remediation_round: 2,
          evidence_remediation_count: 2,
          evidence_remediation_target_slice_ids: ["A"],
        }),
      }],
    };
    const view = buildWorkflowViewModel(primarySlices as never, null, {
      cycles: {
        workflow_id: "W5",
        cycles: [{
          cycle_id: "cyc_1",
          cycle_key: "c1",
          status: "pending",
        }],
      },
      slices: {
        workflow_id: "W5",
        slices: [{
          slice_id: "S1",
          cycle_id: "cyc_1",
          cycle_key: "c1",
          status: "failed",
        }],
      },
    });
    expect(view.execution.cycles[0].slices[0].remediations[0]).toMatchObject({
      kind: "evidence",
      label: "自动补齐证据中（第 2 轮）",
      target_slice_ids: ["A"],
    });
  });

  it("carries remediation fields through the legacy steps fallback", () => {
    const view = buildWorkflowViewModel(null, {
      id: "W3",
      task_id: "T3",
      steps: [
        step({
          step_id: "L1.c1.implement",
          loop_id: "L1",
          cycle_key: "c1",
          body_step_id: "implement",
          slice_kind: "loop_body",
          status: "failed",
          ...evidenceRemediation({
            evidence_remediation_round: 2,
            evidence_remediation_count: 2,
            evidence_remediation_target_slice_ids: ["A"],
          }),
        } as never),
      ],
    });
    expect(view.source).toBe("steps");
    expect(view.slices[0].evidence_remediation).toMatchObject({
      label: "自动补齐证据中（第 2 轮）",
      target_slice_ids: ["A"],
    });
    expect(view.loops[0].evidence_remediation?.label).toBe(
      "自动补齐证据中（第 2 轮）");
    expect(view.loops[0].cycles[0].evidence_remediation?.label).toBe(
      "自动补齐证据中（第 2 轮）");
    expect(view.evidence_remediation?.label).toBe("自动补齐证据中（第 2 轮）");
    expect(view.rework_in_progress_count).toBe(0);
  });
});

it("keeps disabled in-flight evidence repair paused without a retry date", () => {
  const [view] = normalizeRemediations(evidenceRemediation({
    evidence_remediation_paused: true,
    evidence_remediation_in_progress: false,
  }));
  expect(view.status).toBe("paused");
  expect(aggregateRemediations([{ evidence_remediation: view }])[0].status).toBe("paused");
});
