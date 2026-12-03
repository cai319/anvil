import { describe, expect, it } from "vitest";
import type { WorkflowContract } from "./api/workflows";
import {
  bindingMapFromRows,
  bindingRowsFrom,
  contractBlockerLabel,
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
    expect(view.mapping[0]).not.toHaveProperty("cycleId");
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
