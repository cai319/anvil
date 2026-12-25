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
  expect(screen.getByRole("button", { name: /整理数据 · 子代理运行中/ }).title).toContain("未占用角色");
  expect(screen.getByText("子代理运行中").dataset.wait).toBe("subagent");
  rerender(graph({ activity: "delegation", held: false }));
  expect(screen.getByText("等子任务").dataset.wait).toBe("delegation");
  rerender(graph({ activity: "reply", held: false }));
  expect(screen.getByText("等回复").dataset.wait).toBe("reply");
  rerender(graph({ activity: "idle", held: null }));
  expect(screen.getByText("等待唤醒").title).toContain("占用情况未知");
  rerender(graph());
  expect(screen.queryByText("等待唤醒")).toBeNull();
});
