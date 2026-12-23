// @vitest-environment jsdom
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { cleanup, fireEvent, render, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Role, Task, Workflow } from "../../../app/api";
import { buildWorkflowViewModel } from "../model/workflowViewModel";
import { WorkflowSummary } from "./WorkflowSummary";
import { WorkflowGraph } from "./WorkflowGraph";
import { TaskWorkflowPanel } from "../../tasks/components/taskDetail/TaskWorkflowPanel";

afterEach(() => cleanup());

const RETRY_AT = "2026-12-18T10:00:00Z";

const PREDECESSOR = {
  slice_id: "deliver.C4.implement",
  logical_step_id: "implement",
  reason: "lane_barrier",
  direct_slice_id: "deliver.C2.implement",
  direct_cycle_key: "C2",
  direct_logical_step_id: "implement",
  direct_status: "pending",
  failed_slice_id: "deliver.C1.implement",
  failed_cycle_key: "C1",
  failed_logical_step_id: "implement",
  failed_status: "failed",
  failed_failure_reason: "agent_exit_1",
  failed_next_retry_at: null,
  failed_retrying: false,
};

function makeViewModel() {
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
      kind: "delivery",
      status: "running",
      cycles: ["C1", "C2", "C3", "C4", "C5"],
      body: ["implement", "verify"],
      concurrency: "serial",
      slice_count: 10,
      done_count: 2,
      ever_done_count: 3,
      rework_in_progress_count: 1,
      rework_round: 2,
      parallel_capable: true,
      attention_cycle_keys: ["C1", "C2", "C3", "C4", "C5"],
      active_cycle_keys: ["C1", "C2", "C3", "C4", "C5"],
      attention_cycle_count: 5,
      active_cycle_count: 5,
      failed_cycle_keys: ["C1"],
      retrying_cycle_keys: ["C5"],
      lane_queued_cycle_keys: ["C4"],
      rework_cycle_keys: ["C3"],
      running_cycle_keys: ["C2"],
      ready_cycle_keys: [],
      failed_cycle_count: 1,
      retrying_cycle_count: 1,
      lane_queued_cycle_count: 1,
      rework_cycle_count: 1,
      running_cycle_count: 1,
      ready_cycle_count: 0,
      ready_slice_count: 0,
      blocked_predecessors: [PREDECESSOR],
    }],
    cycles: [
      {
        cycle_key: "C1", title: "认证", loop_item_id: "L1", status: "failed",
        attention: true, attention_kind: "failed", attention_states: ["failed"],
        failed: true, failed_slice_count: 1,
        failed_slice_ids: ["deliver.C1.implement"],
      },
      {
        cycle_key: "C2", title: "支付", loop_item_id: "L1", status: "running",
        attention: true, attention_kind: "active", attention_states: ["active"],
        active: true, active_slice_count: 1,
        active_slice_ids: ["deliver.C2.implement"],
      },
      {
        cycle_key: "C3", title: "对账", loop_item_id: "L1", status: "pending",
        rework_in_progress: true, rework_round: 2,
        rework_in_progress_count: 1,
        attention: true, attention_kind: "rework", attention_states: ["rework"],
      },
      {
        cycle_key: "C4", title: "通知", loop_item_id: "L1", status: "pending",
        attention: true, attention_kind: "lane_queued",
        attention_states: ["lane_queued"], lane_queued: true,
        lane_queued_slice_count: 1,
        lane_queued_slice_ids: ["deliver.C4.implement"],
        blocked_predecessors: [PREDECESSOR],
      },
      {
        cycle_key: "C5", title: "退款", loop_item_id: "L1", status: "pending",
        attention: true, attention_kind: "retrying",
        attention_states: ["retrying"], retrying: true,
        next_retry_at: RETRY_AT, retrying_slice_count: 1,
        retrying_slice_ids: ["deliver.C5.implement"],
      },
    ],
    slices: [
      {
        step_id: "deliver.C1.implement", cycle_key: "C1", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "failed", failure_reason: "agent_exit_1", recovery_count: 5,
        failure_state: "failed", attention_kind: "failed", ever_done: true,
      },
      {
        step_id: "deliver.C2.implement", cycle_key: "C2", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "running",
      },
      {
        step_id: "deliver.C3.implement", cycle_key: "C3", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "pending", rework_in_progress: true, rework_round: 2,
        last_cause: "rework_reset", ever_done: true,
      },
      {
        step_id: "deliver.C4.implement", cycle_key: "C4", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "pending", attention_kind: "lane_queued",
        blocked_reason: "lane_barrier",
        blocked: {
          state: "blocked", reason: "lane_barrier",
          object_id: "deliver.C2.implement",
        },
        blocked_predecessor: PREDECESSOR,
      },
      {
        step_id: "deliver.C5.implement", cycle_key: "C5", loop_item_id: "L1",
        logical_step_id: "implement", slice_kind: "loop_body", slice_index: 0,
        status: "pending", failure_reason: "agent_exit_1", recovery_count: 2,
        next_retry_at: RETRY_AT, failure_state: "retrying",
        attention_kind: "retrying", blocked_reason: "retry_backoff",
      },
    ],
    done_count: 2,
    ever_done_count: 3,
    rework_in_progress_count: 1,
    total_count: 10,
    aggregate_status: "failed",
    attention_cycle_keys: ["C1", "C2", "C3", "C4", "C5"],
    attention_cycle_count: 5,
    active_cycle_count: 5,
    failed_cycle_count: 1,
    retrying_cycle_count: 1,
    lane_queued_cycle_count: 1,
    rework_cycle_count: 1,
    running_cycle_count: 1,
    ready_cycle_count: 0,
    parallel_capable: true,
  }, workflow);

  return { workflow, viewModel };
}

function taskModel(
  workflow: Workflow,
  viewModel: ReturnType<typeof buildWorkflowViewModel>,
  wfView: "list" | "graph" | "exec",
) {
  return {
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
    wfView,
    setWfView: () => {},
    roles: [] as Role[],
    children: [],
    runs: [],
    setReviewStep: () => {},
    setRuntimeFocus: () => {},
    selectTab: () => {},
    refreshWorkflow: async () => {},
    refreshWorkflowAux: () => {},
    refreshWorkflowHistory: () => {},
  } as never;
}

describe("workflow summary attention view (#497)", () => {
  it("lists multiple attention cycles with counts and expandable overflow", () => {
    const { workflow, viewModel } = makeViewModel();
    const { container } = render(createElement(WorkflowSummary, {
      workflow,
      taskStatus: "in_progress" as Task["status"],
      metrics: null,
      diff: null,
      viewModel,
    }));

    const text = container.textContent ?? "";
    expect(text).toContain("关注迭代 5");
    expect(text).toContain("失败 1");
    expect(text).toContain("待重试 1");
    expect(text).toContain("Lane 排队 1");
    expect(text).toContain("认证");
    expect(text).toContain("失败 · 待恢复");
    expect(text).toContain("退款");
    expect(text).toContain(`待重试（退避至 ${RETRY_AT}）`);
    expect(text).toContain("通知");
    expect(text).toContain("Lane 排队（前驱失败）");
    expect(text).toContain("C2 / deliver.C2.implement");
    expect(text).toContain("C1 / deliver.C1.implement");
    // Overflow: total count shown, remaining cycles revealed on expand.
    const attention = container.querySelector(
      ".wf-summary-attention") as HTMLElement;
    expect(attention).toBeTruthy();
    expect(attention.textContent).not.toContain("对账");
    const toggle = within(attention).getByRole("button", { name: /还有 2 个/ });
    fireEvent.click(toggle);
    expect(attention.textContent).toContain("对账");
    expect(attention.textContent).toContain("返工中 · 第 2 轮");
    expect(attention.textContent).toContain("支付");
    expect(attention.textContent).toContain("进行中");
    expect(within(attention).getByRole("button", { name: "收起" })).toBeTruthy();
  });

  it("uses derived concurrency and never renders legacy serial / 并行 0", () => {
    const { workflow, viewModel } = makeViewModel();
    const html = renderToStaticMarkup(createElement(WorkflowSummary, {
      workflow,
      taskStatus: "in_progress" as Task["status"],
      metrics: null,
      diff: null,
      viewModel,
    }));
    expect(html).not.toContain("并行 0");
    expect(html).toContain("并行 1");
  });
});

describe("workflow list and graph attention view (#497)", () => {
  it("renders failed, retrying, Lane-queued and rework cycles in the list view", () => {
    const { workflow, viewModel } = makeViewModel();
    const html = renderToStaticMarkup(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow, viewModel, "list"),
    }));
    expect(html).toContain("认证");
    expect(html).toContain("失败 · 待恢复");
    expect(html).toContain("退款");
    expect(html).toContain(`待重试（退避至 ${RETRY_AT}）`);
    expect(html).toContain("通知");
    expect(html).toContain("Lane 排队（前驱失败）");
    expect(html).toContain("C2 / deliver.C2.implement");
    expect(html).toContain("C1 / deliver.C1.implement");
    expect(html).toContain("对账");
    expect(html).toContain("返工中 · 第 2 轮");
    expect(html).toContain("支付");
    expect(html).not.toContain("并行 0");
  });

  it("shows attention cycles on the graph node and switches/expands in detail", () => {
    const { viewModel } = makeViewModel();
    const { container } = render(createElement(WorkflowGraph, {
      viewModel,
      roles: [],
      busy: false,
      onOpenReview: () => {},
      onRetry: () => {},
    }));

    const loopNode = container.querySelector(".wf-loop-node") as HTMLElement;
    expect(loopNode).toBeTruthy();
    expect(loopNode.textContent).toContain("认证");
    expect(loopNode.textContent).toContain("失败 · 待恢复");
    expect(loopNode.textContent).toContain("退款");
    expect(loopNode.textContent).toContain("待重试");
    expect(loopNode.textContent).toContain("+3");
    expect(loopNode.querySelectorAll(".wf-loop-focus")).toHaveLength(2);
    expect(loopNode.textContent).not.toContain(RETRY_AT);
    expect(loopNode.title).toContain(RETRY_AT);
    expect(loopNode.textContent).not.toContain("串行");
    expect(loopNode.title).toContain("通知");
    expect(loopNode.title).toContain("C1 / deliver.C1.implement");

    fireEvent.click(loopNode);
    const detail = container.querySelector(".wf-detail") as HTMLElement;
    expect(detail).toBeTruthy();
    // Default focus is the failed attention cycle.
    const attention = detail.querySelector(
      ".wf-detail-attention") as HTMLElement;
    expect(attention).toBeTruthy();
    expect(attention.textContent).toContain("关注迭代 5");
    expect(attention.textContent).toContain("认证");
    expect(attention.textContent).toContain("失败 · 待恢复");
    expect(attention.textContent).not.toContain("对账");

    const toggle = within(attention).getByRole("button", { name: /还有 2 个/ });
    fireEvent.click(toggle);
    const reworkSwitch = attention.querySelector(
      '[data-cycle-key="C3"]',
    ) as HTMLElement;
    expect(reworkSwitch).toBeTruthy();
    fireEvent.click(reworkSwitch);
    const head = detail.querySelector(".wf-detail-head") as HTMLElement;
    expect(head.textContent).toContain("对账");
    expect(head.textContent).toContain("返工中 · 第 2 轮");
  });

  it("expands and switches to attention cycles from the list loop summary", () => {
    const { workflow, viewModel } = makeViewModel();
    const { container } = render(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow, viewModel, "list"),
    }));
    const attention = container.querySelector(".wf-loop-attention") as HTMLElement;
    expect(attention).toBeTruthy();
    expect(attention.textContent).not.toContain("对账");
    fireEvent.click(within(attention).getByRole("button", { name: /还有 2 个/ }));
    const rework = attention.querySelector(
      '[data-cycle-key="C3"]',
    ) as HTMLElement;
    expect(rework).toBeTruthy();
    fireEvent.click(rework);
    const opened = Array.from(container.querySelectorAll(".wf-slice-item"))
      .filter((node) => (node as HTMLDetailsElement).open === true);
    expect(opened.some((node) => node.textContent?.includes("对账"))).toBe(true);
  });
});
