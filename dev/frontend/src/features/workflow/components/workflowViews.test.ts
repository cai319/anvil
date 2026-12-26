import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Role, Task, Workflow } from "../../../app/api";
import type { ExecutionCycle, ExecutionSlice } from "../api/workflows";
import { WorkflowGraph } from "./WorkflowGraph";
import { ExecutionPanel } from "../../tasks/components/taskDetail/ExecutionPanel";
import { TaskWorkflowPanel } from "../../tasks/components/taskDetail/TaskWorkflowPanel";
import { step } from "../../../testUtils";
import { buildWorkflowViewModel } from "../model/workflowViewModel";

function fixture() {
  const workflow = {
    id: "W1",
    task_id: "T1",
    status: "running",
    created_at: "2026-12-15T00:00:00Z",
    updated_at: "2026-12-15T00:00:00Z",
    steps: [
      step({ step_id: "scope", title: "范围确认", status: "approved", role_slug: "pm" }),
      step({
        step_id: "L1", title: "认证循环", slice_kind: "loop_header",
        loop_id: "L1", status: "running", depends_on: ["scope"],
      }),
      step({
        step_id: "L1.c1.execute", title: "实现", slice_kind: "loop_body",
        loop_id: "L1", cycle_key: "c1", body_step_id: "execute",
        role_slug: "dev", status: "running",
      }),
      step({
        step_id: "L1.c1.verify", title: "验证", slice_kind: "loop_body",
        loop_id: "L1", cycle_key: "c1", body_step_id: "verify",
        role_slug: "qa", status: "pending",
      }),
    ],
  } as unknown as Workflow;

  const slices = {
    workflow_id: "W1",
    task_id: "T1",
    loops: [{
      loop_item_id: "L1", kind: "refactor", parent_loop_item_id: null,
      depth: 0, status: "running", cycles: ["c1"], body: ["execute", "verify"],
      concurrency: "parallel", slice_count: 2, done_count: 0,
      pending_decision_count: 2,
    }],
    cycles: [{
      cycle_key: "c1", title: "认证", loop_item_id: "L1", status: "running",
      slice_count: 2, done_count: 0, pending_decision_count: 2,
      phase: "expand", delivers: ["登录接口"], acceptance: ["刷新保持登录"],
      entry: [], blocked_by: [],
    }],
    slices: [
      {
        step_id: "scope", slice_id: "scope", title: "范围确认", role_slug: "pm",
        cycle_key: "scope", loop_item_id: null, logical_step_id: "scope",
        slice_kind: "plain", slice_index: 0, status: "approved",
      },
      {
        step_id: "L1.c1.execute", slice_id: "L1.c1.execute", title: "实现",
        role_slug: "dev", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "execute", slice_kind: "loop_body", slice_index: 0,
        status: "running", pending_decision_id: "dec-1",
        waiting_for_human: true, waiting_reason: "decision_pending",
        waiting_since: "2026-12-15T01:00:00Z",
      },
      {
        step_id: "L1.c1.verify", slice_id: "L1.c1.verify", title: "验证",
        role_slug: "qa", cycle_key: "c1", loop_item_id: "L1",
        logical_step_id: "verify", slice_kind: "loop_body", slice_index: 1,
        status: "pending",
      },
    ],
    done_count: 1,
    total_count: 3,
    aggregate_status: "running",
  };

  const execution = {
    cycles: {
      workflow_id: "W1",
      cycles: [{
        cycle_id: "cyc_1",
        cycle_key: "c1",
        loop_item_id: "L1",
        title: "认证",
        state: "published",
        status: "running",
        slice_count: 2,
        done_count: 0,
        entry_slice_id: "L1.c1.execute",
        entry_logical_step_id: "execute",
        delivers: ["登录接口"],
        acceptance: ["刷新保持登录"],
        entry: [],
        blocked_by: [],
      }] as ExecutionCycle[],
      loops: [],
      total: 1,
    },
    slices: {
      workflow_id: "W1",
      slices: [{
        slice_id: "L1.c1.execute",
        step_id: "L1.c1.execute",
        logical_step_id: "execute",
        cycle_id: "cyc_1",
        cycle_key: "c1",
        loop_item_id: "L1",
        is_entry_slice: true,
        status: "running",
        role_slug: "dev",
        title: "实现",
        slice_kind: "loop_slice",
        slice_index: 0,
        depends_on: [],
        cycle_blocked_by: [],
      }, {
        slice_id: "L1.c1.verify",
        step_id: "L1.c1.verify",
        logical_step_id: "verify",
        cycle_id: "cyc_1",
        cycle_key: "c1",
        loop_item_id: "L1",
        is_entry_slice: false,
        status: "pending",
        role_slug: "qa",
        title: "验证",
        slice_kind: "loop_slice",
        slice_index: 1,
        depends_on: [],
        cycle_blocked_by: [],
      }] as ExecutionSlice[],
      total: 2,
    },
  };

  const viewModel = buildWorkflowViewModel(slices, workflow, execution);
  return { workflow, viewModel, slices, execution };
}

function taskModel(
  workflow: Workflow,
  viewModel: ReturnType<typeof buildWorkflowViewModel>,
  wfView: "graph" | "list" | "exec",
) {
  return {
    id: "T1",
    task: {
      id: "T1", status: "in_progress", issue_board_enabled: true,
    } as unknown as Task,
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
  } as never;
}

function expectSharedSlicesFields(html: string) {
  expect(html).toContain("阶段 扩展");
  expect(html).not.toContain("阶段 expand");
  expect(html).toContain("待决策 2");
  expect(html).toContain("等待人工");
  expect(html).toContain("decision_pending");
}

describe("workflow views render consistently from one WorkflowViewModel", () => {
  it("renders slices key fields in the graph, list and execution board", () => {
    const { workflow, viewModel } = fixture();

    const graphHtml = renderToStaticMarkup(createElement(WorkflowGraph, {
      viewModel,
      roles: [],
      busy: false,
      onOpenReview: () => {},
      onRetry: () => {},
    }));
    expect(graphHtml).toContain("循环");
    expect(graphHtml).toContain("认证");
    expect(graphHtml).toContain("循环 L1");
    expect(graphHtml).toContain("认证循环");
    expect(graphHtml).toContain("迭代 0/1 · 块 0/2");
    expect(graphHtml).toContain("关注：认证 · 进行中 · 执行 0/2 · 阶段 扩展");
    expectSharedSlicesFields(graphHtml);

    const listHtml = renderToStaticMarkup(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow, viewModel, "list"),
    }));
    expect(listHtml).toContain("列表");
    expect(listHtml).toContain("认证");
    expect(listHtml).toContain("循环 L1");
    expect(listHtml).toContain("认证循环");
    expect(listHtml).toContain("迭代 0/1 · 块 0/2");
    expect(listHtml).toContain("关注：认证 · 进行中 · 执行 0/2 · 阶段 扩展");
    expectSharedSlicesFields(listHtml);

    const execHtml = renderToStaticMarkup(createElement(ExecutionPanel, {
      viewModel,
      loading: false,
      error: null,
      onRefresh: () => {},
    }));
    expect(execHtml).toContain("执行看板");
    expect(execHtml).toContain("认证");
    expectSharedSlicesFields(execHtml);
  });

  it("renders the task workflow graph view from the shared view model", () => {
    const { workflow, viewModel } = fixture();
    const html = renderToStaticMarkup(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow, viewModel, "graph"),
    }));
    expect(html).toContain("图谱");
    expectSharedSlicesFields(html);
  });
});

it("keeps the cycle and slice in sync with the current attempt on all three views", () => {
  const { workflow, slices, execution } = fixture();
  Object.assign(slices.slices[1], {
    waiting_for_human: false, pending_decision_id: null, subagent_hint: true, run_id: "current",
  });
  const running = execution.slices.slices[0];
  running.run_id = "current";
  for (const activity of ["subagent", "reply", "delivery"] as const) {
    const viewModel = buildWorkflowViewModel(slices, workflow, execution,
      { current: { activity, held: false } });
    for (const mode of ["graph", "list", "exec"] as const) {
      const html = renderToStaticMarkup(createElement(TaskWorkflowPanel, {
        model: taskModel(workflow, viewModel, mode),
      }));
      expect(html, mode).toContain("只读子代理");
      expect(html, mode).toContain(`data-wait="${activity}"`);
      if (mode === "exec") {
        expect(html.split(`data-wait="${activity}"`), mode).toHaveLength(3);
      }
    }
  }
  running.run_id = "older";
  const viewModel = buildWorkflowViewModel(slices, workflow, execution,
    { current: { activity: "subagent", held: true } });
  const html = renderToStaticMarkup(createElement(TaskWorkflowPanel, {
    model: taskModel(workflow, viewModel, "exec"),
  }));
  expect(html).toContain("只读子代理");
  expect(html).not.toContain('data-wait="subagent"');
});
