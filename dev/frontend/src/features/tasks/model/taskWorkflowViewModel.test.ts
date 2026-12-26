import { describe, expect, it } from "vitest";
import type { Workflow } from "../../../app/api";
import type { WorkflowSlices, WorkflowSummary } from "../../workflow/api/workflows";
import { cycleDisplayMeta, displayStepMeta, loopDisplayMeta, phaseDisplayMeta, stepStatusTitle } from "../../workflow/model/workflowViewModel";
import { step } from "../../../testUtils";
import { buildTaskDetailWorkflowViewModel } from "./taskWorkflowViewModel";

function workflow(id = "W1"): Workflow {
  return {
    id,
    task_id: "T1",
    status: "running",
    created_at: "2026-12-15T00:00:00Z",
    updated_at: "2026-12-15T00:00:00Z",
    steps: [
      step({ step_id: "S1", title: "实现", status: "running" }),
      step({ step_id: "S2", title: "验证", status: "pending" }),
    ],
  } as unknown as Workflow;
}

function slices(workflowId = "W1"): WorkflowSlices {
  return {
    workflow_id: workflowId,
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      title: null,
      kind: "delivery",
      parent_loop_item_id: null,
      depth: 0,
      status: "running",
      cycles: ["c1"],
      body: ["implement"],
      concurrency: "parallel",
      slice_count: 1,
      done_count: 0,
      ever_done_count: 0,
      rework_in_progress_count: 0,
      rework_round: 0,
      pending_decision_count: 0,
      evidence_remediation_count: 0,
      evidence_remediation_paused: false,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 0,
      evidence_remediation_strategy: null,
      evidence_remediation_next_at: null,
      evidence_remediation_target_slice_ids: [],
      context_remediation_count: 0,
      context_remediation_paused: false,
      context_remediation_in_progress: false,
      context_remediation_round: 0,
      context_remediation_strategy: null,
      context_remediation_next_at: null,
      context_remediation_target_slice_ids: [],
      attention_cycle_keys: [],
      active_cycle_keys: [],
      attention_cycle_count: 0,
      active_cycle_count: 0,
      failed_cycle_keys: [],
      retrying_cycle_keys: [],
      lane_queued_cycle_keys: [],
      rework_cycle_keys: [],
      running_cycle_keys: ["c1"],
      ready_cycle_keys: [],
      failed_cycle_count: 0,
      retrying_cycle_count: 0,
      lane_queued_cycle_count: 0,
      rework_cycle_count: 0,
      running_cycle_count: 1,
      ready_cycle_count: 0,
      ready_slice_count: 0,
      parallel_capable: true,
      blocked_predecessors: [],
    }],
    cycles: [{
      cycle_key: "c1",
      title: "认证",
      loop_item_id: "L1",
      status: "running",
      slice_count: 1,
      done_count: 0,
      ever_done_count: 0,
      rework_in_progress_count: 0,
      rework_round: 0,
      rework_in_progress: false,
      pending_decision_count: 0,
      evidence_remediation_count: 0,
      evidence_remediation_paused: false,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 0,
      evidence_remediation_strategy: null,
      evidence_remediation_next_at: null,
      evidence_remediation_target_slice_ids: [],
      context_remediation_count: 0,
      context_remediation_paused: false,
      context_remediation_in_progress: false,
      context_remediation_round: 0,
      context_remediation_strategy: null,
      context_remediation_next_at: null,
      context_remediation_target_slice_ids: [],
      active: true,
      attention: true,
      attention_kind: "active",
      attention_states: ["active"],
      failed: false,
      retrying: false,
      lane_queued: false,
      failed_slice_count: 0,
      retrying_slice_count: 0,
      lane_queued_slice_count: 0,
      active_slice_count: 1,
      ready_slice_count: 0,
      ready: false,
      failed_slice_ids: [],
      retrying_slice_ids: [],
      lane_queued_slice_ids: [],
      active_slice_ids: ["L1.c1.implement"],
      next_retry_at: null,
      blocked_predecessors: [],
      delivers: ["登录"],
      acceptance: ["刷新保持登录"],
      entry: [],
      blocked_by: [],
      phase: null,
    }],
    slices: [{
      step_id: "L1.c1.implement",
      title: "实现",
      role_slug: "dev",
      cycle_key: "c1",
      loop_item_id: "L1",
      logical_step_id: "implement",
      parent_slice_id: null,
      slice_kind: "loop_body",
      slice_index: 0,
      status: "running",
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
    }] as unknown as WorkflowSlices["slices"],
    done_count: 0,
    ever_done_count: 0,
    total_count: 1,
    rework_in_progress_count: 0,
    aggregate_status: "running",
    attention_cycle_keys: [],
    attention_cycle_count: 0,
    active_cycle_count: 0,
    failed_cycle_count: 0,
    retrying_cycle_count: 0,
    lane_queued_cycle_count: 0,
    rework_cycle_count: 0,
    running_cycle_count: 1,
    ready_cycle_count: 0,
    parallel_capable: false,
    waiting_for_human: true,
    waiting_reason: "decision_pending",
    waiting_since: "2026-12-15T01:00:00Z",
    evidence_remediation_count: 0,
    evidence_remediation_paused: false,
    evidence_remediation_in_progress: false,
    evidence_remediation_round: 0,
    evidence_remediation_strategy: null,
    evidence_remediation_next_at: null,
    evidence_remediation_target_slice_ids: [],
    context_remediation_count: 0,
    context_remediation_paused: false,
    context_remediation_in_progress: false,
    context_remediation_round: 0,
    context_remediation_strategy: null,
    context_remediation_next_at: null,
    context_remediation_target_slice_ids: [],
  };
}

describe("buildTaskDetailWorkflowViewModel", () => {
  it("returns null until a workflow is available", () => {
    expect(buildTaskDetailWorkflowViewModel(null, slices())).toBeNull();
    expect(buildTaskDetailWorkflowViewModel(null, null)).toBeNull();
  });

  it("builds slices-first once the slices response matches the displayed workflow", () => {
    const view = buildTaskDetailWorkflowViewModel(workflow("W1"), slices("W1"));
    expect(view?.source).toBe("slices");
    expect(view?.workflow_id).toBe("W1");
    expect(view?.loops[0]).toMatchObject({
      loop_item_id: "L1",
      kind: "delivery",
      concurrency: "parallel",
      status: "running",
    });
    expect(view?.loops[0].cycles[0].phase).toBeNull();
    expect(view?.waiting_for_human).toBe(true);
    expect(view?.waiting_reason).toBe("decision_pending");
    expect(view?.loops[0].slices[0]).toMatchObject({
      step_id: "L1.c1.implement",
      waiting_for_human: true,
      waiting_reason: "decision_pending",
      waiting_since: "2026-12-15T01:00:00Z",
    });
  });

  it("ignores slices belonging to another workflow and falls back to steps", () => {
    const view = buildTaskDetailWorkflowViewModel(workflow("W1"), slices("W-OLD"));
    expect(view?.source).toBe("steps");
    expect(view?.loops).toEqual([]);
    expect(view?.standalone.map((slice) => slice.step_id)).toEqual(["S1", "S2"]);
    expect(view?.status).toBe("running");
  });

  it("falls back to steps when slices are not loaded yet", () => {
    const view = buildTaskDetailWorkflowViewModel(workflow("W1"), null);
    expect(view?.source).toBe("steps");
    expect(view?.total_count).toBe(2);
  });

  it("is deterministic for identical inputs", () => {
    const wf = workflow("W1");
    const sl = slices("W1");
    const first = buildTaskDetailWorkflowViewModel(wf, sl);
    const second = buildTaskDetailWorkflowViewModel(wf, sl);
    expect(first).toEqual(second);
  });

  it("scopes execution read models to the displayed workflow", () => {
    const wf = workflow("W1");
    const sl = slices("W1");
    const cycles = {
      workflow_id: "W1",
      cycles: [{
        cycle_id: "cyc_1", cycle_key: "c1", loop_item_id: "L1",
        title: "认证", state: "published", status: "running",
        slice_count: 1, done_count: 0, entry_slice_id: "L1.c1.implement",
        entry_logical_step_id: "implement", delivers: [], acceptance: [],
        entry: [], blocked_by: [],
      }],
      loops: [],
      total: 1,
    };
    const executionSlices = {
      workflow_id: "W1",
      slices: [{
        slice_id: "L1.c1.implement", step_id: "L1.c1.implement",
        logical_step_id: "implement", cycle_id: "cyc_1", cycle_key: "c1",
        loop_item_id: "L1", is_entry_slice: true, status: "running",
        role_slug: "dev", title: "实现", slice_kind: "loop_slice",
        slice_index: 0, depends_on: [], cycle_blocked_by: [],
      }],
      total: 1,
    };

    const matched = buildTaskDetailWorkflowViewModel(wf, sl, {
      cycles, slices: executionSlices,
    });
    expect(matched?.execution.cycles[0].cycleId).toBe("cyc_1");
    expect(matched?.execution.cycles[0].slices[0]).toMatchObject({
      pendingDecisionId: null,
      waitingForHuman: true,
      waitingReason: "decision_pending",
    });

    const stale = buildTaskDetailWorkflowViewModel(wf, sl, {
      cycles: { ...cycles, workflow_id: "W-OLD" },
      slices: { ...executionSlices, workflow_id: "W-OLD" },
    });
    expect(stale?.execution.cycles).toEqual([]);
    expect(stale?.execution.standalone).toEqual([]);
  });

  it("renders the workflow view model from a compact summary fallback", () => {
    const summary: WorkflowSummary = {
      id: "W1",
      task_id: "T1",
      status: "running",
      created_by: "pm",
      created_at: "2026-12-15T00:00:00Z",
      approved_at: null,
      updated_at: "2026-12-15T00:00:00Z",
      termination_reason: null,
      terminated_at: null,
      previous_workflow_id: null,
      execution_no: 1,
      weight: "standard",
      weight_source: "default",
      weight_reason: null,
      definition_hash: null,
      finished_at: null,
      template_id: null,
      template_version: null,
      pending_revision: null,
      steps: [
        {
          workflow_id: "W1", step_id: "S1", title: "实现", role_slug: "dev",
          status: "running", kind: "task", gate: false, slice_kind: "plain",
          cycle_key: "S1", loop_item_id: null, logical_step_id: "S1",
          parent_slice_id: null, source_step_id: null, slice_index: 0,
          depends_on: [], on_reject: [], run_id: "R1", subagent_hint: false,
          verifier_role: null, reviewer: null, recovery_count: 0,
          next_retry_at: null, failure_reason: null, decision_authority: "",
          risk_level: "normal", updated_at: "2026-12-15T00:00:00Z",
          waiting_for_human: true, waiting_reason: "gate",
          waiting_since: "2026-12-15T01:00:00Z",
          ready: false, blocked_reason: null, blocked: null,
          evidence_remediation_count: 0,
          evidence_remediation_paused: false,
          evidence_remediation_in_progress: false,
          evidence_remediation_round: 0,
          evidence_remediation_strategy: null,
          evidence_remediation_next_at: null,
          evidence_remediation_target_slice_ids: [],
          context_remediation_count: 0,
          context_remediation_paused: false,
          context_remediation_in_progress: false,
          context_remediation_round: 0,
          context_remediation_strategy: null,
          context_remediation_next_at: null,
          context_remediation_target_slice_ids: [],
        },
        {
          workflow_id: "W1", step_id: "S2", title: "验证", role_slug: "qa",
          status: "pending", kind: "task", gate: false, slice_kind: "plain",
          cycle_key: "S2", loop_item_id: null, logical_step_id: "S2",
          parent_slice_id: null, source_step_id: null, slice_index: 0,
          depends_on: ["S1"], on_reject: [], run_id: null, subagent_hint: false,
          verifier_role: null, reviewer: null, recovery_count: 0,
          next_retry_at: null, failure_reason: null, decision_authority: "",
          risk_level: "normal", updated_at: "2026-12-15T00:00:00Z",
          waiting_for_human: false, waiting_reason: null,
          waiting_since: null,
          ready: false, blocked_reason: null, blocked: null,
          evidence_remediation_count: 0,
          evidence_remediation_paused: false,
          evidence_remediation_in_progress: false,
          evidence_remediation_round: 0,
          evidence_remediation_strategy: null,
          evidence_remediation_next_at: null,
          evidence_remediation_target_slice_ids: [],
          context_remediation_count: 0,
          context_remediation_paused: false,
          context_remediation_in_progress: false,
          context_remediation_round: 0,
          context_remediation_strategy: null,
          context_remediation_next_at: null,
          context_remediation_target_slice_ids: [],
        },
      ],
      done_count: 0,
      total_count: 2,
      aggregate_status: "running",
      waiting_for_human: true,
      waiting_reason: "gate",
      waiting_since: "2026-12-15T01:00:00Z",
      evidence_remediation_count: 0,
      evidence_remediation_paused: false,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 0,
      evidence_remediation_strategy: null,
      evidence_remediation_next_at: null,
      evidence_remediation_target_slice_ids: [],
      context_remediation_count: 0,
      context_remediation_paused: false,
      context_remediation_in_progress: false,
      context_remediation_round: 0,
      context_remediation_strategy: null,
      context_remediation_next_at: null,
      context_remediation_target_slice_ids: [],
    };

    const fallback = buildTaskDetailWorkflowViewModel(summary, null);
    expect(fallback?.source).toBe("steps");
    expect(fallback?.workflow_id).toBe("W1");
    expect(fallback?.total_count).toBe(2);
    expect(fallback?.standalone.map((slice) => slice.step_id))
      .toEqual(["S1", "S2"]);
    expect(fallback?.standalone[0]).toMatchObject({
      waiting_for_human: true,
      waiting_reason: "gate",
      waiting_since: "2026-12-15T01:00:00Z",
      run_id: "R1",
    });
    expect(fallback?.waiting_for_human).toBe(true);

    // A stale slices payload from another execution must not override the summary.
    const mismatched = buildTaskDetailWorkflowViewModel(summary, slices("W-OLD"));
    expect(mismatched?.source).toBe("steps");
    expect(mismatched?.standalone.map((slice) => slice.step_id))
      .toEqual(["S1", "S2"]);

    // Matching slices remain the single WorkflowViewModel source and keep WaitFacts.
    const slicesFirst = buildTaskDetailWorkflowViewModel(summary, slices("W1"));
    expect(slicesFirst?.source).toBe("slices");
    expect(slicesFirst?.loops[0].cycles[0].waiting_for_human).toBe(true);
    expect(slicesFirst?.loops[0].cycles[0].waiting_reason).toBe("decision_pending");
  });
});

describe("live run waits", () => {
  it("uses the same exact-attempt evidence on slices, phases, cycles and loops", () => {
    const data = slices();
    Object.assign(data.slices[0], { run_id: "r", waiting_for_human: false, waiting_reason: null });
    const summary = { id: "W1", run_waits: { r: { activity: "subagent" as const, held: false } } };
    const view = buildTaskDetailWorkflowViewModel(workflow(), data, null, summary)!;
    const slice = view.slices[0];
    const loop = view.loops[0];
    const cycle = loop.cycles[0];
    for (const meta of [
      displayStepMeta(slice), cycleDisplayMeta(cycle), loopDisplayMeta(loop),
      phaseDisplayMeta({ status: "running", slices: [slice] }),
    ]) {
      expect(meta).toMatchObject({ tone: "orange", marker: "subagent", label: "子代理运行中" });
    }
    expect(stepStatusTitle(slice)).toContain("未占用前台");
    expect(displayStepMeta({ ...slice, waiting_for_human: true }).label).toBe("等待人工");
    expect(displayStepMeta({ ...slice, failure_state: "failed" }).tone).toBe("red");
    const idle = { ...slice, runWait: { activity: "reply" as const } };
    const sending = { ...slice, runWait: { activity: "delivery" as const, held: true } };
    expect(phaseDisplayMeta({ status: "running", slices: [idle, sending] }).marker).toBe("delivery");
    expect(phaseDisplayMeta({ status: "running", slices: [sending, slice] }).marker).toBe("subagent");
    expect(phaseDisplayMeta({ status: "running", slices: [idle, slice] }).marker).toBe("subagent");
    expect(phaseDisplayMeta({ status: "running", slices: [idle, { ...slice, runWait: undefined }] }).tone).toBe("orange");
    const history = buildTaskDetailWorkflowViewModel(workflow(), data, null, { ...summary, id: "other" });
    expect(history?.slices[0].runWait).toBeUndefined();
    data.slices[0].run_id = "new-attempt";
    expect(buildTaskDetailWorkflowViewModel(workflow(), data, null, summary)?.slices[0].runWait).toBeUndefined();
  });

  it("keeps quiet waits gray and distinguishes held capacity from computation", () => {
    for (const activity of ["idle", "reply", "delegation", "return", "output"] as const) {
      const meta = displayStepMeta({ status: "running", runWait: { activity, held: false } });
      expect(meta).toMatchObject({ tone: "gray", marker: activity });
    }
    const meta = displayStepMeta({ status: "running", runWait: { activity: "reply", held: true } });
    expect(meta).toMatchObject({ tone: "orange", marker: "held" });
    expect(meta.title).toContain("等回复");
    expect(meta.title).toContain("仍占用前台");
  });
});
