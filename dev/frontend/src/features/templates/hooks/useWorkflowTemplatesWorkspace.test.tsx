// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  getDraft: vi.fn(),
  updateDraft: vi.fn(),
  listWorkflowTemplates: vi.fn(),
  getWorkflowTemplate: vi.fn(),
  createWorkflowTemplate: vi.fn(),
  saveWorkflowTemplateDraft: vi.fn(),
  validateWorkflowTemplate: vi.fn(),
  publishWorkflowTemplate: vi.fn(),
}));
const roleMocks = vi.hoisted(() => ({ roles: vi.fn() }));

vi.mock("../../../app/api", () => ({ api: apiMocks }));
vi.mock("../../../app/queries", () => ({ queries: roleMocks }));

import { useWorkflowTemplatesWorkspace } from "./useWorkflowTemplatesWorkspace";

const v2Draft = {
  schema_version: 2,
  tags: ["audit"],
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
    expect(result.current.definition.role_slots.map((slot) => slot.key))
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
