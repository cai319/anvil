// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type QualityReview } from "../../../app/api";
import { ApiError } from "../../../shared/api/errors";
import { parseTaskTab, visibleTaskTabs } from "../../../shared/domain/taskTab";
import QualityReviews from "./QualityReviews";

const props = { taskId: "T1", boardEnabled: false, initialFindingId: null, terminal: false, roles: [] };
const roles = ["pm", "analyst", "peer", "backup"];
const item: QualityReview = {
  task_id: "T1", id: "R1", mode: "specialist", title: "检查记录范围", scope: "导出清单 v3",
  owner_role: "analyst", peer_roles: [], assignee: "analyst", status: "pending", version: 2,
  finding_id: null, publisher_role: null, created_by: "pm", actions: ["assign"],
  history: [{ actor: "pm", action: "propose", assigned_to: "analyst", note: "核实记录", at: "2026-12-25T12:00:00Z" }],
};
function mockList(items: QualityReview[] = []) {
  return vi.spyOn(api, "listQualityReviews").mockResolvedValue({ items, roles });
}
function mockBoard(status: string) {
  return vi.spyOn(api, "listFindings").mockResolvedValue({
    items: [{ id: "F1", title: "导出差异", status, author_role: "pm" }],
    board_reviewer_roles: ["pm", "backup"],
  } as never);
}
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const change = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("任务决策与复核", () => {
  it("allows an authorized PM decision without an issue board, peer or polling", async () => {
    expect(visibleTaskTabs(false)).toContain("reviews");
    expect(parseTaskTab("reviews")).toBe("reviews");
    const list = mockList();
    const board = mockBoard("draft");
    const create = vi.spyOn(api, "createQualityReview").mockResolvedValue({
      ...item, title: "交付安排", mode: "delegated", owner_role: "pm", assignee: "pm",
    });
    render(<QualityReviews {...props} />);
    await screen.findByText("暂无决策与复核事项");
    click("新建事项");
    change("事项标题", " 交付安排 ");
    change("授权范围或依据", "可选视频可后补");
    change("决策人", "pm");
    expect(screen.queryByText(/复核候选人/)).toBeNull();
    click("创建并授权");
    await screen.findByRole("heading", { name: "交付安排" });
    expect(create).toHaveBeenCalledWith("T1", {
      mode: "delegated", owner_role: "pm", title: "交付安排", scope: "可选视频可后补",
    });
    expect(list).toHaveBeenCalledTimes(1);
    expect(board).not.toHaveBeenCalled();
  });

  it("preserves peer priority but excludes the analyst, creator and publisher", async () => {
    mockList();
    mockBoard("draft");
    const create = vi.spyOn(api, "createQualityReview").mockResolvedValue(item);
    render(<QualityReviews {...props} boardEnabled initialFindingId="F1" />);
    await screen.findByText("此问题尚无关联事项");
    click("新建事项");
    fireEvent.click(screen.getByRole("radio", { name: /独立复核/ }));
    change("事项标题", "独立复算");
    change("授权范围或依据", "本版报告");
    change("分析负责人", "analyst");
    change("问题提交人", "backup");
    const peers = screen.getByRole("combobox", { name: /复核候选人/ });
    for (const role of ["analyst", "pm", "backup"]) {
      expect(within(peers).queryByRole("option", { name: role })).toBeNull();
    }
    fireEvent.change(peers, { target: { value: "human" } });
    fireEvent.change(peers, { target: { value: "peer" } });
    click("创建并授权");
    await waitFor(() => expect(create).toHaveBeenCalledWith("T1", {
      title: "独立复算", scope: "本版报告", mode: "independent", owner_role: "analyst",
      peer_roles: ["human", "peer"], publisher_role: "backup", finding_id: "F1",
    }));
  });

  it("requires a returned or draft finding to establish a new link", async () => {
    mockList();
    mockBoard("submitted");
    render(<QualityReviews {...props} boardEnabled initialFindingId="F1" />);
    await screen.findByText("此问题尚无关联事项");
    click("新建事项");
    expect(screen.getByRole("alert").textContent).toContain("已提交的问题需先退回");
    expect((screen.getByText("创建并授权") as HTMLButtonElement).disabled).toBe(true);
  });

  it("renders server-granted actions, records a note, and refreshes stale assignments", async () => {
    const list = mockList([item]);
    const act = vi.spyOn(api, "actOnQualityReview").mockRejectedValue(new ApiError("审批已变更", 409, {}));
    render(<QualityReviews {...props} />);
    await screen.findByText("核实记录");
    expect(screen.queryByText("支持本版结论")).toBeNull();
    click("重新指派");
    change("指派给", "peer");
    expect((screen.getByText("确认重新指派") as HTMLButtonElement).disabled).toBe(true);
    change("处理意见与依据", "原责任人不可用");
    list.mockResolvedValueOnce({ items: [{ ...item, version: 3, status: "resolved", actions: [] }], roles });
    click("确认重新指派");
    await screen.findByText("v3");
    expect(act).toHaveBeenCalledWith("T1", "R1", {
      action: "assign", role: "peer", version: 2, note: "原责任人不可用",
    });
    expect(screen.getByRole("alert").textContent).toContain("审批已变更");
    expect(screen.queryByText("重新指派")).toBeNull();
  });

  it("opens the requested inbox record and limits independent reassignment to eligible roles", async () => {
    const review: QualityReview = {
      ...item, id: "R2", mode: "independent", title: "核实本版交付", assignee: null,
      finding_id: "F1", publisher_role: "backup", status: "unassigned",
    };
    mockList([item, review]);
    mockBoard("draft");
    const act = vi.spyOn(api, "actOnQualityReview").mockResolvedValue({
      ...review, assignee: "peer", status: "reviewing", version: 3,
    });
    render(<QualityReviews {...props} boardEnabled initialReviewId="R2" />);
    expect(await screen.findByRole("link", { name: "导出差异" })).toBeTruthy();
    click("指定复核角色");
    const eligible = within(screen.getByRole("combobox", { name: "指派给" }));
    for (const name of ["analyst", "pm", "backup"]) {
      expect(eligible.queryByRole("option", { name })).toBeNull();
    }
    change("指派给", "peer");
    change("处理意见与依据", "未参与编写本版");
    click("确认指定复核角色");
    expect(await screen.findByText("v3")).toBeTruthy();
    expect(act).toHaveBeenCalledWith("T1", "R2", {
      action: "assign", role: "peer", version: 2, note: "未参与编写本版",
    });
  });

  it("offers no self-signing when all reviewers contributed to the judgment", async () => {
    mockList([{
      ...item, mode: "independent", assignee: null, status: "unassigned",
      history: [...roles, "human"].map(actor => ({ ...item.history[0], actor, action: "respond" })),
    }]);
    render(<QualityReviews {...props} />);
    await screen.findByText("指定复核角色");
    click("指定复核角色");
    expect(screen.getByText(/没有符合独立性要求/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "确认指定复核角色" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("never substitutes another review for a missing inbox target", async () => {
    mockList([item]);
    render(<QualityReviews {...props} initialReviewId="missing" />);
    expect(await screen.findByText(/未找到指定事项/)).toBeTruthy();
    expect(screen.queryByText("重新指派")).toBeNull();
  });

  it("cancels in-flight reads on unmount and never creates items on terminal tasks", async () => {
    const list = mockList([item]);
    const { unmount } = render(<QualityReviews {...props} terminal />);
    await screen.findByText("核实记录");
    expect(screen.queryByText("新建事项")).toBeNull();
    unmount();
    expect(list.mock.calls[0][1]?.aborted).toBe(true);
  });

  it("explains that withdrawing an unsigned issue also retires the linked issue", async () => {
    mockList([{ ...item, finding_id: "F1", publisher_role: "pm", actions: ["withdraw"] }]);
    mockBoard("draft");
    render(<QualityReviews {...props} boardEnabled />);
    await screen.findByText("核实记录");
    click("撤回问题并结束复核");
    expect(screen.getByRole("alert").textContent).toContain("不能重新提交");
    expect((screen.getByRole("button", { name: "确认撤回问题并结束复核" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
