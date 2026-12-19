// @vitest-environment jsdom
import { createElement } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Role, Task, Workflow } from "../../../app/api";
import { buildWorkflowViewModel } from "../model/workflowViewModel";
import { WorkflowSummary } from "./WorkflowSummary";
import { WorkflowGraph } from "./WorkflowGraph";
import { TaskWorkflowPanel } from "../../tasks/components/taskDetail/TaskWorkflowPanel";
import { ExecutionPanel } from "../../tasks/components/taskDetail/ExecutionPanel";
import { TaskHeader } from "../../tasks/components/TaskHeader";
import { InboxItemActions } from "../../inbox/components/InboxItemActions";
import type { InboxItem } from "../../../app/api";

afterEach(() => cleanup());

function workflow(): Workflow {
  return {
    id: "W1",
    task_id: "T1",
    status: "running",
    created_at: "2026-12-15T00:00:00Z",
    updated_at: "2026-12-15T00:00:00Z",
    steps: [],
  } as unknown as Workflow;
}

function evidenceFields(overrides: Record<string, unknown> = {}) {
  return {
    evidence_remediation_count: 1,
    evidence_remediation_in_progress: false,
    evidence_remediation_round: 0,
    evidence_remediation_strategy: null,
    evidence_remediation_next_at: null,
    evidence_remediation_target_slice_ids: [],
    ...overrides,
  };
}

function contextFields(overrides: Record<string, unknown> = {}) {
  return {
    context_remediation_count: 0,
    context_remediation_in_progress: false,
    context_remediation_round: 0,
    context_remediation_strategy: null,
    context_remediation_next_at: null,
    context_remediation_target_slice_ids: [],
    ...overrides,
  };
}

function makeViewModel(remediation: Record<string, unknown>) {
  return buildWorkflowViewModel({
    workflow_id: "W1",
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      cycles: ["c1"],
      body: ["implement", "verify"],
      concurrency: "serial",
      slice_count: 2,
      done_count: 0,
      rework_in_progress_count: 1,
      rework_round: 1,
    }],
    cycles: [{
      cycle_key: "c1",
      title: "认证",
      loop_item_id: "L1",
      status: "pending",
      slice_count: 2,
      done_count: 0,
      rework_in_progress_count: 1,
      rework_round: 1,
    }],
    slices: [
      {
        step_id: "L1.c1.implement",
        title: "实现",
        role_slug: "dev",
        cycle_key: "c1",
        loop_item_id: "L1",
        logical_step_id: "implement",
        slice_kind: "loop_body",
        slice_index: 0,
        status: "pending",
        rework_in_progress: true,
        rework_round: 1,
        ever_done: true,
        ...evidenceFields(),
        ...contextFields(),
      },
      {
        step_id: "L1.c1.verify",
        title: "验证",
        role_slug: "qa",
        cycle_key: "c1",
        loop_item_id: "L1",
        logical_step_id: "verify",
        slice_kind: "loop_body",
        slice_index: 1,
        status: "failed",
        rework_in_progress: false,
        rework_round: 0,
        ...evidenceFields(),
        ...contextFields(),
        ...remediation,
      },
    ],
    done_count: 0,
    total_count: 2,
    aggregate_status: "pending",
  }, workflow());
}

function taskModel(
  wf: Workflow,
  viewModel: ReturnType<typeof buildWorkflowViewModel>,
  wfView: "list" | "graph" | "exec" = "list",
) {
  return {
    id: "T1",
    task: { id: "T1", status: "in_progress" } as unknown as Task,
    busy: false,
    act: async () => {},
    workflow: wf,
    setWorkflow: () => {},
    displayWorkflow: wf,
    isViewingHistory: false,
    workflowHistory: [],
    viewingWorkflow: null,
    setViewingWorkflow: () => {},
    workflowLoaded: true,
    workflowError: null,
    workflowMetrics: null,
    graphDiff: null,
    taskLeases: null,
    workflowViewModel: viewModel,
    executionLoading: false,
    executionError: null,
    refreshExecution: async () => {},
    reserveInput: "",
    setReserveInput: () => {},
    wfView,
    setWfView: () => {},
    roles: [] as Role[],
    children: [],
    runs: [],
    setReviewStep: () => {},
    setRuntimeFocus: () => {},
    selectTab: () => {},
    refreshWorkflow: async () => {},
    refreshWorkflowAux: async () => {},
    refreshWorkflowHistory: async () => {},
  } as never;
}

describe("automatic remediation views (#508)", () => {
  it("renders in-progress evidence remediation on loop, cycle and slice with target Slice", () => {
    const viewModel = makeViewModel(evidenceFields({
      evidence_remediation_count: 2,
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 2,
      evidence_remediation_strategy: "evidence_remediation_expanded",
      evidence_remediation_target_slice_ids: ["A", "B"],
    }));
    const { container } = render(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow(), viewModel),
    }));
    const text = container.textContent ?? "";
    expect(text).toContain("自动补齐证据中（第 2 轮）");
    expect(text).toContain("目标 Slice：A、B");
    expect(text).toContain("evidence_remediation_expanded");
    expect(text).toContain("L2");
    // Rework stays its own separate, non-contaminated state.
    expect(text).toContain("返工中 · 第 1 轮");

    const badges = Array.from(container.querySelectorAll(".wf-remediation"));
    expect(badges.length).toBeGreaterThan(0);
    expect(badges.some((badge) => (
      badge.getAttribute("data-remediation-kind") === "evidence"
      && badge.getAttribute("data-remediation-status") === "in_progress"
    ))).toBe(true);
    expect(badges.every((badge) => !badge.classList.contains("wf-rework")))
      .toBe(true);

    // Auto-remediation in progress exposes no manual repair entry.
    expect(text).not.toContain("恢复运行时并重试");
    expect(text).not.toContain("需要补充上游证据");
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
  });

  it("renders scheduled retry with next time and updates when state completes", () => {
    const nextAt = "2026-12-19T10:05:00Z";
    const scheduled = makeViewModel(evidenceFields({
      evidence_remediation_count: 3,
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 3,
      evidence_remediation_strategy: "evidence_remediation_backoff",
      evidence_remediation_next_at: nextAt,
      evidence_remediation_target_slice_ids: ["A"],
    }));
    const { container, rerender } = render(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow(), scheduled),
    }));
    let text = container.textContent ?? "";
    expect(text).toContain("已安排自动重试");
    expect(text).toContain(`下次重试：${nextAt}`);
    expect(text).toContain("目标 Slice：A");
    expect(text).toContain("第 3 轮");
    expect(text).toContain("L3");
    expect(text).not.toContain("自动补齐证据中");
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();

    const completed = makeViewModel(evidenceFields({
      evidence_remediation_count: 3,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 3,
      evidence_remediation_strategy: "evidence_remediation_backoff",
      evidence_remediation_next_at: null,
      evidence_remediation_target_slice_ids: ["A"],
    }));
    rerender(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow(), completed),
    }));
    text = container.textContent ?? "";
    expect(text).toContain("自动补齐已完成");
    expect(text).not.toContain(`下次重试：${nextAt}`);
    expect(text).not.toContain("自动补齐证据中");
  });

  it("renders context remediation with clear wording", () => {
    const viewModel = makeViewModel(contextFields({
      context_remediation_count: 1,
      context_remediation_in_progress: true,
      context_remediation_round: 1,
      context_remediation_strategy: "context_remediation",
      context_remediation_target_slice_ids: ["C"],
    }));
    const { container } = render(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow(), viewModel),
    }));
    const text = container.textContent ?? "";
    expect(text).toContain("自动补齐上下文中（第 1 轮）");
    expect(text).toContain("目标 Slice：C");
    expect(text).toContain("context_remediation");
  });

  it("shows remediation state in the workflow summary band", () => {
    const viewModel = makeViewModel(evidenceFields({
      evidence_remediation_count: 2,
      evidence_remediation_in_progress: false,
      evidence_remediation_round: 2,
      evidence_remediation_strategy: "evidence_remediation",
      evidence_remediation_target_slice_ids: ["A"],
    }));
    const { container } = render(createElement(WorkflowSummary, {
      workflow: workflow(),
      taskStatus: "in_progress" as Task["status"],
      metrics: null,
      diff: null,
      viewModel,
    }));
    const text = container.textContent ?? "";
    expect(text).toContain("自动补齐已完成");
    expect(text).toContain("目标 Slice：A");
    expect(text).not.toContain("返工中 1 · 自动补齐");
  });

  it("shows remediation state on graph nodes and in the selected loop detail", () => {
    const nextAt = "2026-12-19T10:05:00Z";
    const viewModel = makeViewModel(evidenceFields({
      evidence_remediation_count: 2,
      evidence_remediation_in_progress: true,
      evidence_remediation_round: 2,
      evidence_remediation_strategy: "evidence_remediation_expanded",
      evidence_remediation_next_at: nextAt,
      evidence_remediation_target_slice_ids: ["A", "B"],
    }));
    const { container } = render(createElement(WorkflowGraph, {
      viewModel,
      roles: [],
      busy: false,
      onOpenReview: () => {},
      onRetry: () => {},
    }));
    const loopNode = container.querySelector(".wf-loop-node") as HTMLElement;
    expect(loopNode).toBeTruthy();
    expect(loopNode.textContent).toContain("已安排自动重试");
    expect(loopNode.title).toContain(`下次重试：${nextAt}`);
    expect(loopNode.title).toContain("目标 Slice：A、B");
    fireEvent.click(loopNode);
    const detail = container.querySelector(".wf-detail") as HTMLElement;
    expect(detail).toBeTruthy();
    expect(detail.textContent).toContain("已安排自动重试");
    expect(detail.textContent).toContain(`下次重试：${nextAt}`);
    expect(detail.textContent).toContain("目标 Slice：A、B");
  });

  it("shows remediation state in the execution board for cycles and slices", () => {
    const viewModel = buildWorkflowViewModel(null, null, {
      cycles: {
        workflow_id: "W2",
        cycles: [{
          cycle_id: "cyc_1",
          cycle_key: "c1",
          loop_item_id: "L1",
          status: "pending",
          slice_count: 1,
          done_count: 0,
          ...evidenceFields({
            evidence_remediation_count: 2,
            evidence_remediation_in_progress: true,
            evidence_remediation_round: 2,
            evidence_remediation_next_at: "2026-12-19T10:05:00Z",
            evidence_remediation_target_slice_ids: ["A"],
          }),
        }],
      },
      slices: {
        workflow_id: "W2",
        slices: [{
          slice_id: "sl_verify",
          step_id: "L1.c1.verify",
          logical_step_id: "verify",
          cycle_id: "cyc_1",
          cycle_key: "c1",
          loop_item_id: "L1",
          status: "failed",
          ...contextFields({
            context_remediation_count: 1,
            context_remediation_in_progress: true,
            context_remediation_round: 1,
            context_remediation_strategy: "context_remediation",
            context_remediation_target_slice_ids: ["C"],
          }),
        }],
      },
    });
    const { container } = render(createElement(ExecutionPanel, {
      viewModel,
      loading: false,
      error: null,
      onRefresh: () => {},
    }));
    const text = container.textContent ?? "";
    expect(text).toContain("已安排自动重试");
    expect(text).toContain("目标 Slice：A");
    expect(text).toContain("自动补齐上下文中（第 1 轮）");
    expect(text).toContain("目标 Slice：C");
    expect(container.querySelectorAll(".wf-remediation").length)
      .toBeGreaterThanOrEqual(2);
  });

  it("shows task-level remediation status in the task header", () => {
    const task = {
      id: "T1",
      title: "任务一",
      status: "in_progress",
      assignees: [],
      assignee: null,
      tags: [],
      workspace: null,
      ...evidenceFields({
        evidence_remediation_count: 2,
        evidence_remediation_in_progress: true,
        evidence_remediation_round: 2,
        evidence_remediation_strategy: "evidence_remediation_expanded",
        evidence_remediation_target_slice_ids: ["A"],
      }),
      ...contextFields(),
    } as unknown as Task;
    const { container } = render(createElement(TaskHeader, { task }));
    const text = container.textContent ?? "";
    expect(text).toContain("自动补齐证据中（第 2 轮）");
    expect(text).toContain("目标 Slice：A");
  });

  it("hides manual runtime-retry actions for deterministic context blockers", () => {
    const autoItem: InboxItem = {
      id: "blocker:W1:S1",
      kind: "blocker",
      title: "步骤 S1 失败",
      detail: "context_input_missing",
      task_id: "T1",
      created_at: "2026-12-19T09:00:00Z",
      meta: {
        failure_class: "context_input_missing",
        runtime_id: "rt_1",
        workflow_id: "W1",
        step_id: "S1",
        todo_id: "todo-1",
      },
    };
    const { container, unmount } = render(createElement(InboxItemActions, {
      item: autoItem,
      disabled: false,
      act: (async (_id: string, fn: () => Promise<unknown>) => fn()) as never,
      approveDraftItem: vi.fn(async () => {}),
      rejectDraftItem: vi.fn(async () => {}),
      openLesson: vi.fn(async () => {}),
      setReviewTarget: vi.fn(),
    }));
    expect(container.textContent).not.toContain("恢复运行时并重试");
    expect(screen.queryByRole("button", { name: "恢复运行时并重试" })).toBeNull();
    expect(container.textContent).toContain("自动修复");
    unmount();

    const quotaItem: InboxItem = {
      id: "blocker:W1:S1",
      kind: "blocker",
      title: "步骤 S1 失败",
      detail: "quota_exhausted",
      task_id: "T1",
      created_at: "2026-12-19T09:00:00Z",
      meta: {
        failure_class: "quota_exhausted",
        runtime_quota_incident: {
          runtime_id: "rt_1",
          workflow_id: "W1",
          step_id: "S1",
          failure_class: "quota_exhausted",
        },
        todo_id: "todo-2",
      },
    };
    render(createElement(InboxItemActions, {
      item: quotaItem,
      disabled: false,
      act: (async (_id: string, fn: () => Promise<unknown>) => fn()) as never,
      approveDraftItem: vi.fn(async () => {}),
      rejectDraftItem: vi.fn(async () => {}),
      openLesson: vi.fn(async () => {}),
      setReviewTarget: vi.fn(),
    }));
    expect(screen.getByRole("button", { name: "恢复运行时并重试" })).toBeTruthy();
  });
});
