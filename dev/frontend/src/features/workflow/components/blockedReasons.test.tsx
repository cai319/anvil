// @vitest-environment jsdom
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Role, Task, Workflow } from "../../../app/api";
import type { ExecutionCycle, ExecutionSlice } from "../api/workflows";
import { buildWorkflowViewModel } from "../model/workflowViewModel";
import { WorkflowGraph } from "./WorkflowGraph";
import { WorkflowSummary } from "./WorkflowSummary";
import { TaskWorkflowPanel } from "../../tasks/components/taskDetail/TaskWorkflowPanel";
import { ExecutionPanel } from "../../tasks/components/taskDetail/ExecutionPanel";
import { step } from "../../../testUtils";

afterEach(() => cleanup());

function fixture() {
  const workflow = {
    id: "W1",
    task_id: "T1",
    status: "running",
    created_at: "2026-12-15T00:00:00Z",
    updated_at: "2026-12-15T00:00:00Z",
    steps: [
      step({
        step_id: "S1", title: "外部步骤", role_slug: "developer",
        status: "pending",
      }),
      step({
        step_id: "S2", title: "就绪步骤", role_slug: "tester",
        status: "pending",
      }),
    ],
  } as unknown as Workflow;

  const slices = {
    workflow_id: "W1",
    task_id: "T1",
    loops: [{
      loop_item_id: "L1",
      kind: "delivery",
      cycles: ["C1", "C2"],
      body: ["audit-code", "audit-security", "verify"],
      concurrency: "serial",
      slice_count: 4,
      done_count: 0,
    }],
    cycles: [
      {
        cycle_key: "C1", title: "认证", loop_item_id: "L1",
        status: "running", slice_count: 2, done_count: 0,
      },
      {
        cycle_key: "C2", title: "支付", loop_item_id: "L1",
        status: "pending", slice_count: 2, done_count: 0,
      },
    ],
    slices: [
      {
        step_id: "sl_audit_code_hash", slice_id: "sl_audit_code_hash",
        title: "审计代码", role_slug: "developer", cycle_key: "C1",
        loop_item_id: "L1", logical_step_id: "audit-code",
        slice_kind: "loop_body", slice_index: 0, status: "running",
      },
      {
        step_id: "sl_audit_security_hash", slice_id: "sl_audit_security_hash",
        title: "审计安全", role_slug: "developer", cycle_key: "C1",
        loop_item_id: "L1", logical_step_id: "audit-security",
        slice_kind: "loop_body", slice_index: 1, status: "pending",
      },
      {
        step_id: "sl_gate_hash", slice_id: "sl_gate_hash",
        title: "门禁验证", role_slug: "tester", cycle_key: "C2",
        loop_item_id: "L1", logical_step_id: "verify",
        slice_kind: "loop_body", slice_index: 0, status: "pending",
        ready: false, blocked_reason: "cycle_gate",
        blocked: {
          state: "blocked", reason: "cycle_gate",
          object_id: "cyc_gate_1", detail: "cycle_blocked_by=cyc_gate_1",
        },
      },
      {
        step_id: "sl_dep_hash", slice_id: "sl_dep_hash",
        title: "依赖步骤", role_slug: "tester", cycle_key: "C2",
        loop_item_id: "L1", logical_step_id: "audit-security",
        slice_kind: "loop_body", slice_index: 1, status: "pending",
        ready: false, blocked_reason: "dependency",
        blocked: {
          state: "blocked", reason: "dependency",
          object_id: "S1", detail: "dependency=S1:pending",
        },
      },
      {
        step_id: "S1", slice_id: "S1", title: "外部步骤",
        role_slug: "developer", cycle_key: "S1", loop_item_id: null,
        logical_step_id: "S1", slice_kind: "plain", slice_index: 0,
        status: "pending", ready: false, blocked_reason: "role_busy",
        blocked: {
          state: "blocked", reason: "role_busy",
          object_id: "developer", detail: "role_busy=developer",
        },
      },
      {
        step_id: "S2", slice_id: "S2", title: "就绪步骤",
        role_slug: "tester", cycle_key: "S2", loop_item_id: null,
        logical_step_id: "S2", slice_kind: "plain", slice_index: 1,
        status: "pending", ready: true,
      },
    ],
    done_count: 0,
    total_count: 6,
    aggregate_status: "running",
  };

  const execution = {
    cycles: {
      workflow_id: "W1",
      cycles: [{
        cycle_id: "cyc_1", cycle_key: "C2", loop_item_id: "L1",
        title: "支付", state: "published", status: "pending",
        slice_count: 1, done_count: 0,
        entry_slice_id: "sl_gate_hash", entry_logical_step_id: "verify",
        delivers: [], acceptance: [], entry: [], blocked_by: [],
      }] as ExecutionCycle[],
      loops: [],
      total: 1,
    },
    slices: {
      workflow_id: "W1",
      slices: [{
        slice_id: "sl_gate_hash",
        step_id: "sl_gate_hash",
        logical_step_id: "verify",
        cycle_id: "cyc_1", cycle_key: "C2", loop_item_id: "L1",
        is_entry_slice: true, status: "pending", role_slug: "tester",
        title: "门禁验证", slice_kind: "loop_slice", slice_index: 0,
        depends_on: [], cycle_blocked_by: [],
        ready: false, blocked_reason: "cycle_gate",
        blocked: {
          state: "blocked", reason: "cycle_gate",
          object_id: "cyc_gate_1", detail: "cycle_blocked_by=cyc_gate_1",
        },
      }] as ExecutionSlice[],
      total: 1,
    },
  };

  const viewModel = buildWorkflowViewModel(slices, workflow, execution);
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

describe("Blocked(reason) visibility across views (#499)", () => {
  it("surfaces blocked labels and tooltips in the workflow summary", () => {
    const { workflow, viewModel } = fixture();
    const { container } = render(createElement(WorkflowSummary, {
      workflow,
      taskStatus: "in_progress" as Task["status"],
      metrics: null,
      diff: null,
      viewModel,
    }));
    const text = container.textContent ?? "";
    expect(text).toContain("角色忙碌");
    expect(text).toContain("迭代门禁未满足");
    expect(text).toContain("等待依赖完成");
    const titles = Array.from(container.querySelectorAll("[title]"))
      .map((node) => node.getAttribute("title") ?? "")
      .join("\n");
    expect(titles).toContain("role_busy=developer");
    expect(titles).toContain("cycle_blocked_by=cyc_gate_1");
  });

  it("renders labels, tooltips and custom Logical Step names in the list view", () => {
    const { workflow, viewModel } = fixture();
    const { container } = render(createElement(TaskWorkflowPanel, {
      model: taskModel(workflow, viewModel, "list"),
    }));
    const text = container.textContent ?? "";
    expect(text).toContain("角色忙碌");
    expect(text).toContain("迭代门禁未满足");
    expect(text).toContain("等待依赖完成");
    expect(text).toContain("可执行");
    // Custom logical steps render instead of the generic execute fallback.
    expect(text).toContain("audit-code");
    expect(text).toContain("验证");

    const titles = Array.from(container.querySelectorAll("[title]"))
      .map((node) => node.getAttribute("title") ?? "")
      .join("\n");
    expect(titles).toContain("developer");
    expect(titles).toContain("role_busy=developer");
    expect(titles).toContain("cyc_gate_1");
    expect(titles).toContain("cycle_blocked_by=cyc_gate_1");
    expect(titles).toContain("dependency=S1:pending");
  });

  it("shows blocked labels and tooltips on graph nodes and in graph detail", () => {
    const { viewModel } = fixture();
    const { container } = render(createElement(WorkflowGraph, {
      viewModel,
      roles: [],
      busy: false,
      onOpenReview: () => {},
      onRetry: () => {},
    }));

    const nodes = Array.from(container.querySelectorAll(".wf-node")) as HTMLElement[];
    const loopNode = nodes.find((node) => node.classList.contains("wf-loop-node"))!;
    expect(loopNode).toBeTruthy();
    expect(loopNode.textContent).toContain("audit-code");
    expect(loopNode.textContent).toContain("迭代门禁未满足");
    expect(loopNode.title).toContain("cyc_gate_1");

    const roleNode = nodes.find((node) => (node.textContent ?? "").includes("S1"))!;
    expect(roleNode).toBeTruthy();
    expect(roleNode.textContent).toContain("角色忙碌");
    expect(roleNode.title).toContain("角色：developer");
    expect(roleNode.title).toContain("role_busy=developer");

    const readyNode = nodes.find((node) => (node.textContent ?? "").includes("S2"))!;
    expect(readyNode.textContent).toContain("可执行");

    fireEvent.click(loopNode);
    const detail = container.querySelector(".wf-detail") as HTMLElement;
    expect(detail).toBeTruthy();
    expect(detail.textContent).toContain("audit-code");
    expect(detail.textContent).toContain("audit-security");
    expect(detail.textContent).toContain("迭代门禁未满足");
    expect(detail.textContent).toContain("等待依赖完成");
    const detailTitles = Array.from(detail.querySelectorAll("[title]"))
      .map((node) => node.getAttribute("title") ?? "")
      .join("\n");
    expect(detailTitles).toContain("cyc_gate_1");
    expect(detailTitles).toContain("dependency=S1:pending");

    fireEvent.click(roleNode);
    const stepDetail = container.querySelector(".wf-step-detail") as HTMLElement;
    expect(stepDetail).toBeTruthy();
    expect(stepDetail.textContent).toContain("角色忙碌");
    expect(stepDetail.textContent).toContain("developer");
    const fact = stepDetail.querySelector('[data-blocked-reason="role_busy"]') as HTMLElement;
    expect(fact).toBeTruthy();
    expect(fact.title).toContain("role_busy=developer");
  });

  it("keeps blocked labels consistent in the execution board", () => {
    const { workflow, viewModel } = fixture();
    const html = renderToStaticMarkup(createElement(ExecutionPanel, {
      viewModel,
      loading: false,
      error: null,
      onRefresh: () => {},
    }));
    expect(html).toContain("迭代门禁未满足");
    expect(html).not.toContain("阻塞 cycle_gate");
    expect(html).toContain("cyc_gate_1");
    expect(html).toContain("cycle_blocked_by=cyc_gate_1");
    expect(workflow).toBeTruthy();
  });
});
