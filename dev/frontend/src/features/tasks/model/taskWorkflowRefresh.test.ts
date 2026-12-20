import { describe, expect, it } from "vitest";
import type { WorkflowSummary, WorkflowSummaryStep } from "../../workflow/api/workflows";
import {
  shouldLoadWorkflowDetail,
  workflowSummaryFingerprint,
} from "./taskWorkflowRefresh";

function step(overrides: Partial<WorkflowSummaryStep> = {}): WorkflowSummaryStep {
  return {
    workflow_id: "W1",
    step_id: "S1",
    title: "实现",
    role_slug: "dev",
    status: "running",
    kind: "task",
    gate: false,
    slice_kind: "plain",
    cycle_key: "S1",
    loop_item_id: null,
    logical_step_id: "S1",
    parent_slice_id: null,
    source_step_id: null,
    slice_index: 0,
    depends_on: [],
    on_reject: [],
    run_id: "R1",
    subagent_hint: false,
    verifier_role: null,
    reviewer: null,
    recovery_count: 0,
    next_retry_at: null,
    failure_reason: null,
    decision_authority: "",
    risk_level: "normal",
    updated_at: "2026-12-15T00:00:00Z",
    waiting_for_human: false,
    waiting_reason: null,
    waiting_since: null,
    ready: false,
    blocked_reason: null,
    blocked: null,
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
    ...overrides,
  };
}

function summary(
  overrides: Partial<WorkflowSummary> = {},
  steps: WorkflowSummaryStep[] = [step()],
): WorkflowSummary {
  return {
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
    steps,
    done_count: 0,
    total_count: 2,
    aggregate_status: "running",
    waiting_for_human: false,
    waiting_reason: null,
    waiting_since: null,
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
    ...overrides,
  };
}

describe("workflowSummaryFingerprint", () => {
  it("is empty without a workflow", () => {
    expect(workflowSummaryFingerprint(null)).toBe("");
    expect(workflowSummaryFingerprint(undefined)).toBe("");
  });

  it("is stable for identical summaries and ignores object identity", () => {
    expect(workflowSummaryFingerprint(summary()))
      .toBe(workflowSummaryFingerprint(summary()));
  });

  it("changes when summary progress, steps or waiting facts change", () => {
    const base = workflowSummaryFingerprint(summary());
    expect(workflowSummaryFingerprint(summary({ status: "done" })))
      .not.toBe(base);
    expect(workflowSummaryFingerprint(summary({ done_count: 1 })))
      .not.toBe(base);
    expect(workflowSummaryFingerprint(summary({}, [step({ status: "approved" })])))
      .not.toBe(base);
    expect(workflowSummaryFingerprint(summary({}, [step({
      waiting_for_human: true,
      waiting_reason: "gate",
      waiting_since: "2026-12-15T01:00:00Z",
    })]))).not.toBe(base);
    expect(workflowSummaryFingerprint(summary({}, [step({
      updated_at: "2026-12-15T02:00:00Z",
    })]))).not.toBe(base);
    expect(workflowSummaryFingerprint(summary({
      pending_revision: { draft_id: "D1", impact: null, created_by: "pm" },
    }))).not.toBe(base);
  });

  it("changes when automatic remediation round, backoff time or completion state changes", () => {
    const base = workflowSummaryFingerprint(summary());
    expect(workflowSummaryFingerprint(summary({
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 2,
    }))).not.toBe(base);
    expect(workflowSummaryFingerprint(summary({
      evidence_remediation_next_at: "2026-12-19T10:05:00Z",
    }))).not.toBe(base);
    expect(workflowSummaryFingerprint(summary({
      context_remediation_in_progress: true,
      context_remediation_round: 1,
      context_remediation_strategy: "context_remediation",
    }))).not.toBe(base);
    expect(workflowSummaryFingerprint(summary({}, [step({
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 2,
      evidence_remediation_strategy: "evidence_remediation_expanded",
      evidence_remediation_target_slice_ids: ["A"],
    })]))).not.toBe(base);
    const scheduled = workflowSummaryFingerprint(summary({}, [step({
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 2,
      evidence_remediation_next_at: "2026-12-19T10:05:00Z",
    })]));
    const retried = workflowSummaryFingerprint(summary({}, [step({
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 2,
      evidence_remediation_next_at: "2026-12-19T10:15:00Z",
    })]));
    expect(retried).not.toBe(scheduled);
  });
});

describe("shouldLoadWorkflowDetail", () => {
  it("never loads full workflow detail while polling the chat tab", () => {
    const current = summary();
    expect(shouldLoadWorkflowDetail({
      summary: current,
      loadedFingerprint: null,
      tab: "chat",
    })).toBe(false);
    expect(shouldLoadWorkflowDetail({
      summary: current,
      loadedFingerprint: null,
      tab: "chat",
      force: true,
    })).toBe(false);
  });

  it("loads detail once when the workflow tab first views a summary", () => {
    const current = summary();
    expect(shouldLoadWorkflowDetail({
      summary: current,
      loadedFingerprint: null,
      tab: "workflow",
    })).toBe(true);
  });

  it("skips detail on repeated polls while the summary is unchanged", () => {
    const current = summary();
    const loaded = workflowSummaryFingerprint(current);
    expect(shouldLoadWorkflowDetail({
      summary: current,
      loadedFingerprint: loaded,
      tab: "workflow",
    })).toBe(false);
  });

  it("reloads detail when the summary changes or the user forces a refresh", () => {
    const before = summary();
    const after = summary({}, [step({ status: "approved" })]);
    const loadedBefore = workflowSummaryFingerprint(before);
    expect(shouldLoadWorkflowDetail({
      summary: after,
      loadedFingerprint: loadedBefore,
      tab: "workflow",
    })).toBe(true);
    expect(shouldLoadWorkflowDetail({
      summary: after,
      loadedFingerprint: workflowSummaryFingerprint(after),
      tab: "workflow",
      force: true,
    })).toBe(true);
  });

  it("does not fetch current detail while viewing a historical execution", () => {
    expect(shouldLoadWorkflowDetail({
      summary: summary(),
      loadedFingerprint: null,
      tab: "workflow",
      isViewingHistory: true,
      force: true,
    })).toBe(false);
  });

  it("does not fetch detail before a summary exists", () => {
    expect(shouldLoadWorkflowDetail({
      summary: null,
      loadedFingerprint: null,
      tab: "workflow",
    })).toBe(false);
    expect(shouldLoadWorkflowDetail({
      summary: null,
      loadedFingerprint: null,
      tab: "workflow",
      force: true,
    })).toBe(false);
  });
});
