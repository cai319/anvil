// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type BoardDraft } from "../../../app/api";
import * as dialogs from "../../../shared/ui/dialogs";
import { DraftApprovalCard } from "./DraftApprovalCard";

const draft: BoardDraft = {
  id: "D1", kind: "workflow", status: "pending", created_at: "", created_by: "agent:cindy",
  source_task: "T1", goal: "验收交付包", draft_revision: "rev-a",
  tree: { quality_review_plan: [
    { title: "交付日期", scope: "可选视频可否后补", mode: "delegated", owner_role: "pm",
      recommendation: "视频在发布后补交" },
  ] },
};
const props = {
  busy: false, running: false, draft, act: async (fn: () => Promise<unknown>) => { await fn(); },
  refreshDrafts: vi.fn(), refreshWorkflow: vi.fn(), displayNameFor: (slug: string) => slug,
};
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const change = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const ready = () => waitFor(() =>
  expect((screen.getByText("修改") as HTMLButtonElement).disabled).toBe(false));

beforeEach(() => {
  vi.spyOn(api, "getDraftParticipants").mockResolvedValue({
    roles: ["pm", "dev", "peer"], add: [], missing: [],
  });
  vi.spyOn(api, "approveDraft").mockResolvedValue({ landed: [] });
  vi.spyOn(api, "updateDraft").mockResolvedValue(draft);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState({}, "", "/");
});

describe("工作流内的决策与复核", () => {
  it("retains each role blocker and only enables approval once all are cleared", async () => {
    const blocked: BoardDraft = { ...draft, role_suggestion_blockers: [
      { draft_id: "D2", status: "pending", apply_mode: "authorize", requested_assignees: ["qa"],
        reason: "pending_role_suggestion", created_at: "" },
      { draft_id: "D3", status: "approved", apply_mode: "authorize", requested_assignees: ["pm"],
        reason: "authorization_not_consumed", planner: "cindy", unbound_roles: ["pm"], created_at: "" },
    ] };
    const view = render(<DraftApprovalCard {...props} draft={blocked} />);
    await ready();
    const button = screen.getByRole("button", { name: "先处理角色建议" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toBe("先处理角色建议 D2（qa）；角色授权已批准，等待 cindy 创建/绑定（未绑定：pm）");
    expect(screen.getByText(button.title)).toBeTruthy();
    view.rerender(<DraftApprovalCard {...props} />);
    expect((screen.getByRole("button", { name: /批准工作流及/ }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("focuses the linked draft and approves the edits in one request", async () => {
    window.history.replaceState({}, "", "/tasks/T1?tab=chat&draft=D1");
    render(<DraftApprovalCard {...props} />);
    await ready();
    expect(document.activeElement?.id).toBe("proposal-D1");
    expect(screen.getByText("管理决策")).toBeTruthy();
    expect(screen.getByText("可选视频可否后补")).toBeTruthy();
    expect(screen.getByText("Cindy 建议")).toBeTruthy();
    expect(screen.getByText(/视频在发布后补交/)).toBeTruthy();
    expect(screen.getByText(/不会自动判定通过/)).toBeTruthy();
    click("修改");
    change("处理方式", "independent");
    change("分析负责人", "dev");
    change("事项标题", "交付核实");
    change("授权范围或核实依据", "核实本次报告与交付包版本一致");
    change("发起时机", "completion");
    change(/建议方案与理由/, "请提供版本一致的交付报告");
    expect(screen.getByText(/将请求人工指派/)).toBeTruthy();
    const peers = screen.getByRole("combobox", { name: /复核候选/ });
    expect(within(peers).queryByRole("option", { name: "dev" })).toBeNull();
    change(/复核候选/, "peer");
    change(/复核候选/, "human");
    expect(api.approveDraft).not.toHaveBeenCalled();
    click(/批准工作流及/);
    await waitFor(() => expect(api.approveDraft).toHaveBeenCalledWith(["D1"], {
      expected_draft_revision: "rev-a",
      quality_review_plan: [{
        mode: "independent", owner_role: "dev", peer_roles: ["peer", "human"],
        recommendation: "请提供版本一致的交付报告",
        trigger: "completion", title: "交付核实", scope: "核实本次报告与交付包版本一致",
      }],
    }));
    expect(api.updateDraft).not.toHaveBeenCalled();
  });

  it("requires complete new items and prevents carrying edits onto another revision", async () => {
    const view = render(<DraftApprovalCard {...props} />);
    await ready();
    click("＋ 新增安排");
    const isDisabled = () => (screen.getByRole("button", { name: /批准工作流及/ }) as HTMLButtonElement).disabled;
    expect(isDisabled()).toBe(true);
    change("事项标题", "核实边界");
    change("分析负责人", "dev");
    change("授权范围或核实依据", "仅设计用例");
    expect(isDisabled()).toBe(false);
    view.rerender(<DraftApprovalCard {...props} draft={{ ...draft, draft_revision: "rev-b" }} />);
    expect(screen.getByRole("alert").textContent).toContain("草案已更新");
    expect(isDisabled()).toBe(true);
    click("放弃修改并查看新版");
    click(/批准工作流及/);
    await waitFor(() => expect(api.approveDraft).toHaveBeenCalledWith(["D1"], {
      expected_draft_revision: "rev-b", quality_review_plan: draft.tree.quality_review_plan,
    }));
  });

  it("preserves intentional removal across an explicit restart confirmation", async () => {
    vi.spyOn(dialogs, "confirmDialog").mockResolvedValue(true);
    vi.spyOn(dialogs, "promptDialog").mockResolvedValue("重新核对范围");
    render(<DraftApprovalCard {...props} running />);
    await ready();
    click("移除");
    click("批准并启动工作流");
    await waitFor(() => expect(api.approveDraft).toHaveBeenCalledWith(["D1"], {
      restart_running: true, restart_reason: "重新核对范围",
      expected_draft_revision: "rev-a", quality_review_plan: [],
    }));
  });

  it("does not allow approving an unversioned plan but accepts old drafts without a plan", async () => {
    const view = render(<DraftApprovalCard {...props} draft={{ ...draft, draft_revision: undefined }} />);
    expect((screen.getByRole("button", { name: /批准工作流及/ }) as HTMLButtonElement).disabled).toBe(true);
    view.rerender(<DraftApprovalCard {...props} draft={{ ...draft, tree: {}, draft_revision: undefined }} />);
    click("批准并启动工作流");
    await waitFor(() => expect(api.approveDraft).toHaveBeenCalledWith(["D1"]));
  });
});
