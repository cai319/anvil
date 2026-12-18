import { describe, expect, it } from "vitest";
import type { WorkflowContract } from "../api/workflows";
import {
  bindingMapFromRows,
  bindingRowsFrom,
  contractBlockerLabel,
  shouldShowContractPanel,
  workflowContractView,
} from "./workflowContract";

function contract(overrides: Partial<WorkflowContract> = {}): WorkflowContract {
  return {
    workflow_id: "wf-1",
    task_id: "T-1",
    revision_no: 1,
    revision_status: "draft",
    approved_revision_id: null,
    meeple_role_binding: { meeple_dev: "developer" },
    revision_binding: { meeple_dev: "developer" },
    binding_sources: { meeple_dev: "workflow" },
    binding_changed: false,
    roster: ["developer", "tester"],
    role_suggestion_blockers: [],
    steps: [
      {
        step_id: "S1",
        title: "实现",
        role_slug: "developer",
        role_binding_source: "workflow",
        entry: ["brief.md"],
        acceptance: ["测试通过"],
        logical_steps: [
          {
            logical_step_id: "L1",
            title: "写代码",
            role_slug: "developer",
            role_binding_source: "workflow",
          },
        ],
      },
    ],
    has_cycles: false,
    ...overrides,
  };
}

describe("workflowContractView", () => {
  it("shows Meeple→Role mapping with binding source and no cycles", () => {
    const view = workflowContractView(contract());
    expect(view.mapping).toEqual([
      {
        meepleKey: "meeple_dev",
        roleSlug: "developer",
        source: "workflow",
        sourceLabel: "工作流 (workflow)",
        changed: false,
        inRoster: true,
      },
    ]);
    expect(view.steps[0].bindingSource).toBe("workflow");
    expect(view.steps[0].logicalSteps[0].bindingSourceLabel)
      .toBe("工作流 (workflow)");
    expect(view.hasCycles).toBe(false);
    expect(view.definitionLayer).toBe("logical");
    expect(view.legacyExpanded).toBe(false);
    expect(view.mapping[0]).not.toHaveProperty("cycleId");
  });

  it("shows logical steps only, never expanded cycle instance ids", () => {
    const base = contract();
    const view = workflowContractView(contract({
      steps: [
        base.steps[0],
        {
          step_id: "S2",
          title: "交付循环",
          loop_key: "L1",
          role_slug: "developer",
          logical_steps: [
            { logical_step_id: "L1_impl", title: "实现", meeple_slot: "meeple_impl",
              role_slug: "developer" },
            { logical_step_id: "L1_verify", title: "验证", meeple_slot: "meeple_verify",
              role_slug: "tester" },
          ],
        },
      ],
    }));
    expect(view.steps.map((step) => step.stepId)).toEqual(["S1", "S2"]);
    expect(view.steps[1].logicalSteps.map((step) => step.logicalStepId))
      .toEqual(["L1_impl", "L1_verify"]);
    expect(view.steps[1].logicalSteps[1].meepleSlot).toBe("meeple_verify");
    expect(JSON.stringify(view.steps)).not.toMatch(/\.C\d+\./);
    expect(view.hasCycles).toBe(false);
  });

  it("marks legacy expanded revisions explicitly", () => {
    const view = workflowContractView(contract({
      definition_layer: "legacy_expanded",
      legacy_expanded: true,
      has_cycles: true,
    }));
    expect(view.definitionLayer).toBe("legacy_expanded");
    expect(view.legacyExpanded).toBe(true);
  });

  it("marks a binding change and unlocks approval only for a draft", () => {
    const draft = workflowContractView(contract({ binding_changed: true }));
    expect(draft.status).toBe("draft");
    expect(draft.bindingChanged).toBe(true);
    expect(draft.canApprove).toBe(true);
    expect(draft.canReject).toBe(true);
    expect(draft.approveBlockedReason).toBeNull();

    const approved = workflowContractView(contract({ revision_status: "approved" }));
    expect(approved.statusLabel).toBe("已批准");
    expect(approved.canApprove).toBe(false);
    // 已批准的 revision 不可变，不能直接驳回。
    expect(approved.canReject).toBe(false);
  });

  it("per-row change is derived from the frozen revision binding", () => {
    const view = workflowContractView(contract({
      meeple_role_binding: { meeple_dev: "tester" },
      binding_sources: { meeple_dev: "workflow" },
      binding_changed: true,
    }));
    expect(view.mapping[0].roleSlug).toBe("tester");
    expect(view.mapping[0].changed).toBe(true);
  });

  it("locks approval when Role Suggestion blockers exist but allows reject", () => {
    const view = workflowContractView(contract({
      role_suggestion_blockers: [{
        draft_id: "draft-1",
        status: "pending",
        apply_mode: "authorize",
        requested_assignees: ["auditor"],
        missing_roles: ["auditor"],
        unbound_roles: [],
        reason: "pending_role_suggestion",
        created_at: "2026-12-03T00:00:00Z",
      }],
    }));
    expect(view.blockers).toHaveLength(1);
    expect(view.blockers[0].label).toContain("draft-1");
    expect(view.canApprove).toBe(false);
    expect(view.canReject).toBe(true);
    expect(view.approveBlockedReason).toContain("角色建议");
  });

  it("rejected revisions stay locked until a binding change", () => {
    const view = workflowContractView(contract({
      revision_status: "rejected",
      rejection_reason: "角色不对",
    }));
    expect(view.statusLabel).toBe("已驳回");
    expect(view.rejectionReason).toBe("角色不对");
    expect(view.canApprove).toBe(false);
    expect(view.canReject).toBe(false);
  });

  it("flags a bound role that is not in the roster", () => {
    const view = workflowContractView(contract({
      meeple_role_binding: { meeple_dev: "stranger" },
    }));
    expect(view.mapping[0].inRoster).toBe(false);
  });

  it("returns an empty locked view without a contract", () => {
    const view = workflowContractView(null);
    expect(view.canApprove).toBe(false);
    expect(view.canReject).toBe(false);
    expect(view.hasCycles).toBe(false);
  });
});

describe("binding editor helpers", () => {
  it("round-trips existing bindings", () => {
    const rows = bindingRowsFrom(contract({
      meeple_role_binding: { meeple_test: "tester", meeple_dev: "developer" },
    }));
    expect(rows).toEqual([
      { meepleKey: "meeple_dev", roleSlug: "developer" },
      { meepleKey: "meeple_test", roleSlug: "tester" },
    ]);
    expect(bindingMapFromRows(rows)).toEqual({
      mapping: { meeple_dev: "developer", meeple_test: "tester" },
      errors: [],
    });
  });

  it("rejects missing roles, bad keys and empty mappings", () => {
    const parsed = bindingMapFromRows([
      { meepleKey: "dev", roleSlug: "developer" },
      { meepleKey: "meeple_qa", roleSlug: "" },
    ]);
    expect(parsed.mapping).toEqual({});
    expect(parsed.errors).toEqual([
      "Meeple key 必须以 meeple_ 开头：dev",
      "meeple_qa 还没有选择角色",
      "至少需要一条 Meeple→Role 绑定",
    ]);
  });
});

describe("contractBlockerLabel", () => {
  it("describes an unconsumed authorization", () => {
    expect(contractBlockerLabel({
      draft_id: "d2",
      status: "approved",
      apply_mode: "authorize",
      requested_assignees: ["auditor"],
      missing_roles: ["auditor"],
      unbound_roles: ["auditor"],
      reason: "authorization_not_consumed",
      planner: "cindy",
      created_at: "2026-12-03T00:00:00Z",
    })).toBe("角色授权已批准，等待 cindy 创建/绑定（未创建：auditor；未绑定：auditor）");
  });
});

describe("shouldShowContractPanel", () => {
  it("hides an approved flat contract with no bindings or logical steps", () => {
    const view = workflowContractView(contract({
      revision_status: "approved",
      approved_revision_id: "rev-1",
      meeple_role_binding: {},
      revision_binding: {},
      binding_sources: {},
      steps: [
        {
          step_id: "T1",
          title: "复现",
          role_slug: "tester",
          role_binding_source: "workflow",
          entry: [],
          acceptance: [],
          logical_steps: [],
        },
      ],
    }));
    expect(shouldShowContractPanel(view, true, false)).toBe(false);
  });

  it("shows pending, blocked, changed and bound contracts", () => {
    const draft = workflowContractView(contract({ revision_status: "draft" }));
    expect(shouldShowContractPanel(draft, true, false)).toBe(true);
    const approvedFlat = contract({
      revision_status: "approved",
      meeple_role_binding: {},
      revision_binding: {},
      binding_sources: {},
      steps: [],
    });
    const blocked = workflowContractView({ ...approvedFlat, role_suggestion_blockers: [
      {
        draft_id: "d1",
        status: "pending",
        reason: "pending_role_suggestion",
        apply_mode: "authorize",
        requested_assignees: ["auditor"],
        missing_roles: [],
        unbound_roles: [],
        planner: "cindy",
        created_at: "2026-12-15T00:00:00Z",
      },
    ] });
    expect(shouldShowContractPanel(blocked, true, false)).toBe(true);
    const changed = workflowContractView({ ...approvedFlat, binding_changed: true });
    expect(shouldShowContractPanel(changed, true, false)).toBe(true);
    const bound = workflowContractView(contract({ revision_status: "approved" }));
    expect(shouldShowContractPanel(bound, true, false)).toBe(true);
  });

  it("waits for the contract load and keeps load errors visible", () => {
    const view = workflowContractView(null);
    expect(shouldShowContractPanel(view, false, false)).toBe(false);
    expect(shouldShowContractPanel(view, false, true)).toBe(true);
  });
});
