// @vitest-environment jsdom
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Role, Task, Workflow } from "../../../app/api";
import { buildWorkflowViewModel } from "../model/workflowViewModel";
import { WorkflowSummary } from "./WorkflowSummary";
import { WorkflowGraph } from "./WorkflowGraph";
import { TaskWorkflowPanel } from "../../tasks/components/taskDetail/TaskWorkflowPanel";

afterEach(() => cleanup());

function fixture() {
  const workflow = {
    id: "W1",
    task_id: "T1",
    status: "running",
    created_at: "2026-12-15T00:00:00Z",
    updated_at: "2026-12-15T00:00:00Z",
    steps: [],
  } as unknown as Workflow;

  const viewModel = buildWorkflowViewModel({
    workflow_id: "W1",
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      cycles: ["c1"],
      body: ["implement", "verify"],
      concurrency: "serial",
      slice_count: 3,
      done_count: 1,
      ever_done_count: 2,
      rework_in_progress_count: 1,
      rework_round: 2,
    }],
    cycles: [{
      cycle_key: "c1",
      title: "认证",
      loop_item_id: "L1",
      status: "pending",
      slice_count: 3,
      done_count: 1,
      ever_done_count: 2,
      rework_in_progress_count: 1,
      rework_round: 2,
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
        rework_round: 2,
        last_cause: "rework_reset",
        ever_done: true,
        feedback: "请按决策意见重做",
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
        status: "approved",
        feedback: "历史反馈",
        rework_count: 3,
        ever_done: true,
      },
      {
        step_id: "L1.c1.other",
        title: "收尾",
        role_slug: "qa",
        cycle_key: "c1",
        loop_item_id: "L1",
        logical_step_id: "other",
        slice_kind: "loop_body",
        slice_index: 2,
        status: "pending",
        ever_done: false,
      },
    ],
    done_count: 1,
    ever_done_count: 2,
    rework_in_progress_count: 1,
    total_count: 3,
    aggregate_status: "pending",
  }, workflow);

  return { workflow, viewModel };
}

function summaryMarkup() {
  const { workflow, viewModel } = fixture();
  return renderToStaticMarkup(createElement(WorkflowSummary, {
    workflow,
    taskStatus: "in_progress" as Task["status"],
    metrics: null,
    diff: null,
    viewModel,
  }));
}

describe("workflow summary and rework badges (#496)", () => {
  it("shows current done and historical ever-done with monotonic progress bar", () => {
    const { workflow, viewModel } = fixture();
    const { container } = render(createElement(WorkflowSummary, {
      workflow,
      taskStatus: "in_progress" as Task["status"],
      metrics: null,
      diff: null,
      viewModel,
    }));
    const text = container.textContent ?? "";
    expect(text).toContain("当前完成");
    expect(text).toContain("历史已执行");
    expect(text).toContain("返工中 1");
    const bar = container.querySelector(".wf-summary-bar i") as HTMLElement;
    expect(bar.style.width).toBe("67%"); // ever_done 2 / total 3
  });

  it("renders 返工中 · 第 N 轮 for rework pending slices and keeps plain pending 待办", () => {
    const html = summaryMarkup();
    expect(html).toContain("历史已执行");

    const { workflow, viewModel } = fixture();
    const listHtml = renderToStaticMarkup(createElement(TaskWorkflowPanel, {
      model: {
        id: "T1",
        task: { id: "T1", status: "in_progress" } as unknown as Task,
        busy: false,
        act: async () => {},
        workflow,
        setWorkflow: () => {},
        displayWorkflow: workflow,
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
        wfView: "list",
        setWfView: () => {},
        roles: [] as Role[],
        children: [],
        runs: [],
        setReviewStep: () => {},
        setRuntimeFocus: () => {},
        selectTab: () => {},
        refreshWorkflow: async () => {},
      } as never,
    }));
    expect(listHtml).toContain("返工中 · 第 2 轮");
    expect(listHtml).toContain("待办");

    const graphHtml = renderToStaticMarkup(createElement(WorkflowGraph, {
      viewModel,
      roles: [],
      busy: false,
      onOpenReview: () => {},
      onRetry: () => {},
    }));
    expect(graphHtml).toContain("返工中 · 第 2 轮");
  });
});
