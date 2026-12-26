// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { step } from "../../../testUtils";
import { buildWorkflowViewModel } from "../model/workflowViewModel";
import type { RunWait } from "../../../shared/domain/runWait";
import { WorkflowGraph } from "./WorkflowGraph";

afterEach(cleanup);

it("changes the node label as background work completes without changing the step status", () => {
  const wf = { id: "W", task_id: "T", steps: [
    step({ step_id: "S1", status: "running", run_id: "r", title: "整理数据" }),
  ] };
  const graph = (wait?: RunWait) => {
    const model = buildWorkflowViewModel(null, wf, null, wait ? { r: wait } : {});
    expect(model.slices[0].status).toBe("running");
    return <WorkflowGraph viewModel={model} roles={[]} busy={false}
      onOpenReview={() => {}} onRetry={() => {}} />;
  };
  const { rerender } = render(graph({ activity: "subagent", held: false }));
  expect(screen.getByRole("button", { name: /整理数据 · 子代理运行中/ }).title).toContain("未占用前台");
  expect(screen.getByText("子代理运行中").dataset.wait).toBe("subagent");
  rerender(graph({ activity: "delegation", held: false }));
  expect(screen.getByText("等子任务").dataset.wait).toBe("delegation");
  rerender(graph({ activity: "reply", held: false }));
  expect(screen.getByText("等回复").dataset.wait).toBe("reply");
  rerender(graph({ activity: "output", held: false }));
  const output = screen.getByText("有输出 · 待唤醒");
  expect(output.dataset.wait).toBe("output");
  expect(output.title).toContain("尚未提交");
  expect(output.title).toContain("未占用前台");
  rerender(graph({ activity: "idle", held: null }));
  expect(screen.getByText("等待唤醒").title).toContain("占用情况未知");
  rerender(graph());
  expect(screen.queryByText("等待唤醒")).toBeNull();
});

it("keeps the planning icon separate from the live pulse, including on long titles", () => {
  const graph = (hint: boolean, activity: RunWait["activity"]) => {
    const wf = { id: "W", task_id: "T", steps: [
      step({ step_id: "S1", status: "running", run_id: "r", title: "长标题".repeat(30),
        subagent_hint: hint, role_slug: "dev" }),
    ] };
    const model = buildWorkflowViewModel(null, wf, null, { r: { activity, held: false } });
    return <WorkflowGraph viewModel={model} roles={[]} busy={false}
      onOpenReview={() => {}} onRetry={() => {}} />;
  };
  const { rerender } = render(graph(true, "idle"));
  expect(screen.getByRole("img", { name: /规划允许使用只读子代理/ })).toBeTruthy();
  expect(screen.getByText("等待唤醒").title).toContain("1 个角色并发名额");
  expect(screen.queryByText("子代理运行中")).toBeNull();
  rerender(graph(true, "delivery"));
  expect(screen.getByRole("img", { name: /规划允许使用只读子代理/ })).toBeTruthy();
  expect(screen.getByText("投递中").dataset.wait).toBe("delivery");
  expect(screen.getByText("投递中").title).toContain("尚未确认");
  expect(screen.queryByText("子代理运行中")).toBeNull();
  rerender(graph(true, "subagent"));
  expect(screen.getByRole("img", { name: /规划允许使用只读子代理/ })).toBeTruthy();
  expect(screen.getByText("子代理运行中").dataset.wait).toBe("subagent");
  rerender(graph(false, "subagent"));
  expect(screen.queryByRole("img", { name: /规划允许使用只读子代理/ })).toBeNull();
  expect(screen.getByText("子代理运行中").dataset.wait).toBe("subagent");
});
