// @vitest-environment jsdom
import { act, cleanup, render, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  getDraft: vi.fn(),
  migrateWorkflowTemplate: vi.fn(),
  updateDraft: vi.fn(),
  listWorkflowTemplates: vi.fn(),
  getWorkflowTemplate: vi.fn(),
  createWorkflowTemplate: vi.fn(),
  saveWorkflowTemplateDraft: vi.fn(),
  validateWorkflowTemplate: vi.fn(),
  publishWorkflowTemplate: vi.fn(),
}));
const confirm = vi.hoisted(() => vi.fn());
vi.mock("../../../shared/ui/dialogs", () => ({ confirmDialog: confirm }));
const roleMocks = vi.hoisted(() => ({ roles: vi.fn() }));

vi.mock("../../../app/api", () => ({ api: apiMocks }));
vi.mock("../../../app/queries", () => ({ queries: roleMocks }));

import { WorkflowInspector } from "../components/workflowTemplates/WorkflowInspector";
import { useWorkflowTemplatesWorkspace } from "./useWorkflowTemplatesWorkspace";

const v2Draft = {
  schema_version: 2,
  tags: ["audit"],
  quality_review_plan: [{ mode: "specialist", owner_role: "scope-splitter", title: "核实范围", scope: "确认交付清单" }],
  quality_review_refs: [{ id: "review-1", version: 2 }],
  meeple_slots: [
    { meeple_key: "meeple_lead", label: "审查负责人" },
    { meeple_key: "meeple_verifier", label: "独立复核" },
  ],
  meeple_role_binding: {
    meeple_lead: "scope-splitter",
    meeple_verifier: "vuln-verifier",
  },
  steps: [
    {
      step_id: "S1", title: "盘点", kind: "split_plan",
      meeple_slot: "meeple_lead", depends_on: [],
    },
    {
      step_id: "S2", title: "审查", kind: "loop",
      split_plan_producer_step_id: "S1", depends_on: ["S1"],
      loop: {
        loop_key: "L1", loop_kind: "delivery",
        body: [
          { logical_step_id: "audit", kind: "task", title: "审查",
            meeple_slot: "meeple_verifier", depends_on: [] },
          { logical_step_id: "decide", kind: "decision", title: "裁决",
            meeple_slot: "meeple_verifier", depends_on: ["audit"] },
        ],
      },
    },
  ],
};

afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/");
  vi.clearAllMocks();
});

describe("useWorkflowTemplatesWorkspace Template draft editing", () => {
  it("shows one inspector scope at a time and preserves unsaved edits", async () => {
    window.history.replaceState({}, "", "/templates?draft=D1");
    roleMocks.roles.mockResolvedValue([]);
    apiMocks.getDraft.mockResolvedValue({ id: "D1", kind: "workflow", goal: "审计", tree: v2Draft });
    const { result } = renderHook(() => useWorkflowTemplatesWorkspace());
    await waitFor(() => expect(result.current.definition.steps).toHaveLength(2));
    const view = render(<WorkflowInspector ws={result.current} />);
    expect(view.queryByText("模板信息")).toBeTruthy();
    act(() => {
      result.current.changeMeta({ description: "未保存" });
      result.current.setSelectedNodeId("S2");
    });
    view.rerender(<WorkflowInspector ws={result.current} />);
    expect(view.queryByText("模板信息")).toBeNull();
    expect(view.queryByText("草案角色映射")).toBeNull();
    expect(view.queryByText("步骤 S2")).toBeTruthy();
    expect(view.queryByText(/循环 Logical Step/)).toBeTruthy();
    act(() => {
      result.current.setSelectedNodeId(null);
      result.current.setSelectedEdge(result.current.edges[0]);
    });
    view.rerender(<WorkflowInspector ws={result.current} />);
    expect(view.queryByText("模板信息")).toBeNull();
    expect(view.queryByText("步骤 S2")).toBeNull();
    act(() => { window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); });
    view.rerender(<WorkflowInspector ws={result.current} />);
    expect(view.queryByDisplayValue("未保存")).toBeTruthy();
  });

  it("loads a Template/Meeple draft directly into the graph editor", async () => {
    window.history.replaceState({}, "", "/templates?draft=D1");
    roleMocks.roles.mockResolvedValue([]);
    apiMocks.getDraft.mockResolvedValue({
      id: "D1", kind: "workflow", goal: "审计", tree: v2Draft,
    });
    const { result } = renderHook(() => useWorkflowTemplatesWorkspace());
    await waitFor(() => expect(result.current.definition.steps).toHaveLength(2));
    expect(result.current.definition.steps[0].kind).toBe("plan_slices");
    expect(result.current.definition.steps[1].loop?.body.map((item) => item.id))
      .toEqual(["audit", "decide"]);
    expect(result.current.definition.slots.map((slot) => slot.key))
      .toEqual(["meeple_lead", "meeple_verifier"]);
    expect(result.current.draftMapping.meeple_lead).toBe("scope-splitter");
    expect(result.current.notice).not.toMatch(/v2|只读|Meeple 与绑定/);
    expect(result.current.editable).toBe(true);
  });

  it("saves graph edits back in the persisted Template/Meeple shape", async () => {
    window.history.replaceState({}, "", "/templates?draft=D1");
    roleMocks.roles.mockResolvedValue([]);
    apiMocks.getDraft.mockResolvedValue({
      id: "D1", kind: "workflow", goal: "审计", tree: v2Draft,
    });
    apiMocks.updateDraft.mockImplementation(async (_id: string, body: { tree: unknown }) => ({
      id: "D1", kind: "workflow", goal: "审计", tree: body.tree,
    }));
    const { result } = renderHook(() => useWorkflowTemplatesWorkspace());
    await waitFor(() => expect(result.current.definition.steps).toHaveLength(2));

    act(() => {
      result.current.changeDefinition({
        ...result.current.definition,
        steps: result.current.definition.steps.map((step) => (
          step.id === "S1" ? { ...step, title: "盘点并冻结基线" } : step
        )),
      });
    });
    await act(async () => {
      await result.current.saveDraftSource();
    });
    const saved = apiMocks.updateDraft.mock.calls[0][1].tree;
    expect(saved.schema_version).toBe(2);
    expect(saved.tags).toEqual(["audit"]);
    expect(saved.quality_review_plan).toEqual(v2Draft.quality_review_plan);
    expect(saved.quality_review_refs).toEqual(v2Draft.quality_review_refs);
    expect(saved.meeple_role_binding).toEqual({
      meeple_lead: "scope-splitter",
      meeple_verifier: "vuln-verifier",
    });
    expect(saved.steps[0]).toMatchObject({
      step_id: "S1", title: "盘点并冻结基线", kind: "split_plan",
      meeple_slot: "meeple_lead",
    });
    expect(saved.steps[1].kind).toBe("loop");
    expect(saved.steps[1].loop.body).toHaveLength(2);
  });
});

describe("template version boundary", () => {
  const legacy = {
    id: "T1", status: "active", name: "旧模板",
    draft: {
      revision: 7,
      definition: {
        schema_version: 1,
        role_slots: [{ key: "leader", label: "负责人", bound_role: "lead" }],
        steps: [{
          id: "prepare", title: "准备", role_slot: "leader", reviewer_slot: "review",
          loop: { body: [{ id: "inspect", role_slot: "review" }] },
        }],
        loop: { from: "prepare", verify: { role_slot: "review" } },
      },
    },
  };
  const load = async () => {
    roleMocks.roles.mockResolvedValue([]);
    apiMocks.listWorkflowTemplates.mockResolvedValue([legacy]);
    apiMocks.getWorkflowTemplate.mockResolvedValue(legacy);
    const { result } = renderHook(() => useWorkflowTemplatesWorkspace());
    await waitFor(() => expect(result.current.legacy).toBe(true));
    return result;
  };

  it("previews v1 slots and both loop formats without writing or publishing v1", async () => {
    const result = await load();
    expect(result.current.editable).toBe(false);
    const { slots, steps, loop } = result.current.definition;
    expect(slots[0].defaultRole).toBe("lead");
    expect(steps[0]).toMatchObject({ meeple_slot: "leader", reviewer_meeple: "review" });
    expect(steps[0].loop?.body[0].meeple_slot).toBe("review");
    expect(loop?.verify?.meeple_slot).toBe("review");
    confirm.mockResolvedValue(false);
    await act(async () => {
      await result.current.onSave();
      await result.current.onPublish();
      await result.current.migrateLegacy();
    });
    expect(apiMocks.saveWorkflowTemplateDraft).not.toHaveBeenCalled();
    expect(apiMocks.publishWorkflowTemplate).not.toHaveBeenCalled();
    expect(apiMocks.migrateWorkflowTemplate).not.toHaveBeenCalled();
  });

  it("keeps failed migration read-only and reloads a successful v2 draft", async () => {
    const result = await load();
    confirm.mockResolvedValue(true);
    apiMocks.migrateWorkflowTemplate.mockRejectedValueOnce(new Error("revision conflict"));
    await act(async () => { await result.current.migrateLegacy(); });
    expect(apiMocks.migrateWorkflowTemplate).toHaveBeenCalledWith("T1", 7);
    expect(result.current.error).toContain("revision conflict");
    expect(result.current.editable).toBe(false);
    const updated = { ...legacy, draft: { revision: 8, definition: v2Draft } };
    apiMocks.migrateWorkflowTemplate.mockResolvedValue({ migration_warnings: ["请复核"] });
    apiMocks.getWorkflowTemplate.mockResolvedValue(updated);
    await act(async () => { await result.current.migrateLegacy(); });
    expect(result.current.notice).toContain("请复核");
    expect(result.current.editable).toBe(true);
    apiMocks.saveWorkflowTemplateDraft.mockResolvedValue(updated);
    await act(async () => { await result.current.onSave(); });
    const body = apiMocks.saveWorkflowTemplateDraft.mock.calls[0][1];
    expect(body.base_revision).toBe(8);
    expect(body.definition.schema_version).toBe(2);
    expect(body.definition).not.toHaveProperty("slots");
    expect(body.definition).not.toHaveProperty("role_slots");
    expect(apiMocks.publishWorkflowTemplate).not.toHaveBeenCalled();
  });
});
