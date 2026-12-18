import { describe, expect, it } from "vitest";
import { parseSplitPlanDraft, splitPlanView } from "./splitPlan";
import type { CycleSplitPlanRow } from "../api/workflows";

const PLAN = {
  cycles: [
    {
      cycle_key: "C1",
      title: "认证",
      delivers: ["登录可选单点"],
      acceptance: ["刷新后登录态保持"],
      entry: ["brief.md"],
      materials: [
        { kind: "file", ref: "src/auth.ts", digest: "sha1", must_read: true },
      ],
      slice_order: ["impl", "verify"],
    },
    {
      cycle_key: "C2",
      title: "支付",
      delivers: ["支付可用"],
      acceptance: ["支付成功回调"],
      materials: [
        { kind: "note", ref: "note-2" },
      ],
      blocked_by: ["C1"],
      slice_order: ["impl", "verify"],
    },
  ],
};

function plannedRow(overrides: Partial<CycleSplitPlanRow> = {}): CycleSplitPlanRow {
  return {
    plan_id: "plan_1",
    workflow_id: "W1",
    loop_item_id: "L1",
    producer_slice_id: "P1",
    plan_hash: "hash",
    state: "planned",
    plan_json: JSON.stringify(PLAN),
    ...overrides,
  };
}

describe("parseSplitPlanDraft", () => {
  it("reports an empty plan instead of throwing", () => {
    const result = parseSplitPlanDraft("   ");
    expect(result.draft).toBeNull();
    expect(result.errors).toEqual(["计划 JSON 不能为空"]);
  });

  it("reports invalid JSON", () => {
    const result = parseSplitPlanDraft("{not json");
    expect(result.draft).toBeNull();
    expect(result.errors[0]).toContain("不是合法的 JSON");
  });

  it("normalizes a valid plan", () => {
    const result = parseSplitPlanDraft(JSON.stringify(PLAN));
    expect(result.errors).toEqual([]);
    expect(result.draft?.cycles.map((cycle) => cycle.key)).toEqual(["C1", "C2"]);
    expect(result.draft?.cycles[0].entryLogicalStepId).toBe("impl");
    expect(result.draft?.cycles[0].materials[0]).toMatchObject({
      ref: "src/auth.ts",
      mustRead: true,
    });
    expect(result.draft?.cycles[1].blockedBy).toEqual(["C1"]);
  });

  it("accepts logical_steps objects as an ordered slice list", () => {
    const result = parseSplitPlanDraft(JSON.stringify({
      cycles: [{
        cycle_key: "C1",
        materials: [{ ref: "n" }],
        logical_steps: [
          { logical_step_id: "impl", title: "实现" },
          { logical_step_id: "verify", title: "验证" },
        ],
      }],
    }));
    expect(result.errors).toEqual([]);
    expect(result.draft?.cycles[0].sliceOrder).toEqual(["impl", "verify"]);
    expect(result.draft?.cycles[0].entryLogicalStepId).toBe("impl");
  });

  it("flags duplicate keys, missing materials and empty slice order", () => {
    const result = parseSplitPlanDraft(JSON.stringify({
      cycles: [
        { cycle_key: "C1", materials: [], slice_order: [] },
        { cycle_key: "C1", materials: [{ ref: "n" }], slice_order: ["x"] },
      ],
    }));
    expect(result.errors).toContain("cycle_key 重复：C1");
    expect(result.errors).toContain("C1 至少需要一个物料");
    expect(result.errors.some((error) => error.includes("slice_order 不能为空"))).toBe(true);
  });

  it("rejects unknown blockers and unarchived must-read materials", () => {
    const result = parseSplitPlanDraft(JSON.stringify({
      cycles: [{
        cycle_key: "C1",
        materials: [{ kind: "file", ref: "a", must_read: true }],
        slice_order: ["impl"],
        blocked_by: ["C9"],
      }],
    }));
    expect(result.errors.some((error) => error.includes("blocked_by 不在计划内：C9"))).toBe(true);
    expect(result.errors.some((error) => error.includes("必读物料缺少 digest"))).toBe(true);
  });

  it("enforces the cycle and slice ceilings", () => {
    const cycles = Array.from({ length: 51 }, (_, index) => ({
      cycle_key: `C${index}`,
      materials: [{ ref: "n" }],
      slice_order: ["impl"],
    }));
    const result = parseSplitPlanDraft(JSON.stringify({ cycles }));
    expect(result.errors.some((error) => error.includes("超过上限 50"))).toBe(true);
  });
});

describe("splitPlanView", () => {
  it("has an empty state", () => {
    const view = splitPlanView(null);
    expect(view.phase).toBe("empty");
    expect(view.label).toBe("未提交");
    expect(view.cycles).toEqual([]);
    expect(view.summary).toEqual({ cycleCount: 0, materialCount: 0, sliceCount: 0 });
  });

  it("surfaces an error state for an unparseable plan", () => {
    const view = splitPlanView(plannedRow({ plan_json: "{bad" }));
    expect(view.phase).toBe("error");
    expect(view.errors[0]).toContain("不是合法的 JSON");
    expect(view.cycles).toEqual([]);
  });

  it("does not expose execution cycles before publish", () => {
    const view = splitPlanView(plannedRow());
    expect(view.phase).toBe("planned");
    expect(view.state).toBe("planned");
    expect(view.cycles).toEqual([]);
    // The review preview exists but is explicitly not an execution cycle.
    expect(view.preview.map((card) => card.key)).toEqual(["C1", "C2"]);
    expect(view.summary).toEqual({ cycleCount: 2, materialCount: 2, sliceCount: 4 });
  });

  it("shows published cycle cards with materials and the entry slice", () => {
    const view = splitPlanView(plannedRow({
      state: "published",
      published_at: "2026-12-03T10:00:00Z",
      cycles: [
        {
          cycle_id: "cyc_c1",
          cycle_key: "C1",
          title: "认证",
          state: "published",
          delivers_json: JSON.stringify(["登录可选单点"]),
          acceptance_json: JSON.stringify(["刷新后登录态保持"]),
          entry_json: JSON.stringify(["brief.md"]),
          blocked_by_json: "[]",
          entry_logical_step_id: "impl",
        },
        {
          cycle_id: "cyc_c2",
          cycle_key: "C2",
          title: "支付",
          state: "published",
          blocked_by_json: JSON.stringify(["C1"]),
          entry_logical_step_id: "impl",
        },
      ],
      materials: [
        {
          material_id: "mat1",
          cycle_id: "cyc_c1",
          kind: "file",
          ref: "src/auth.ts",
          digest: "sha1",
          archived_path: "/archive/auth.ts",
          must_read: 1,
        },
      ],
    }), {
      cyc_c1: [
        { slice_id: "sl_impl", logical_step_id: "impl", slice_index: 0, is_entry_slice: 1 },
        { slice_id: "sl_verify", logical_step_id: "verify", slice_index: 1, is_entry_slice: 0 },
      ],
      cyc_c2: [
        { slice_id: "sl_c2_impl", logical_step_id: "impl", slice_index: 0, is_entry_slice: 1 },
      ],
    });

    expect(view.phase).toBe("published");
    expect(view.label).toBe("已发布");
    expect(view.cycles.map((card) => card.key)).toEqual(["C1", "C2"]);
    expect(view.cycles[0]).toMatchObject({
      cycleId: "cyc_c1",
      entrySlice: "impl",
      entrySliceId: "sl_impl",
      entryRefs: ["brief.md"],
      blockedBy: [],
      sliceOrder: ["impl", "verify"],
    });
    expect(view.cycles[0].entryMaterials).toEqual([
      {
        kind: "file",
        ref: "src/auth.ts",
        digest: "sha1",
        archivedPath: "/archive/auth.ts",
        mustRead: true,
      },
    ]);
    expect(view.cycles[1].blockedBy).toEqual(["C1"]);
    expect(view.summary).toEqual({ cycleCount: 2, materialCount: 1, sliceCount: 3 });
  });

  it("falls back to plan preview when a published row carries no cycle rows", () => {
    const view = splitPlanView(plannedRow({ state: "published" }));
    expect(view.phase).toBe("published");
    expect(view.cycles.map((card) => card.status)).toEqual(["published", "published"]);
  });
});

const APPROVED = [
  { id: "impl", title: "实现", dependsOn: [], roleSlug: "developer" },
  { id: "verify", title: "验证", dependsOn: ["impl"], roleSlug: "tester", verifierRole: "auditor" },
];

describe("parseSplitPlanDraft exact Loop Body validation (#473)", () => {
  it("accepts a plan that covers every approved Logical Step in dependency order", () => {
    const result = parseSplitPlanDraft(JSON.stringify(PLAN), { logicalSteps: APPROVED });
    expect(result.errors).toEqual([]);
  });

  it("rejects missing and extra Logical Steps", () => {
    const missing = parseSplitPlanDraft(JSON.stringify({
      cycles: [{ cycle_key: "C1", materials: [{ ref: "n" }], slice_order: ["impl"] }],
    }), { logicalSteps: APPROVED });
    expect(missing.errors.some((e) => e.includes("缺少") && e.includes("verify"))).toBe(true);

    const extra = parseSplitPlanDraft(JSON.stringify({
      cycles: [{ cycle_key: "C1", materials: [{ ref: "n" }], slice_order: ["impl", "verify", "ghost"] }],
    }), { logicalSteps: APPROVED });
    expect(extra.errors.some((e) => e.includes("多出") && e.includes("ghost"))).toBe(true);
  });

  it("rejects illegal dependency order and mismatched depends_on", () => {
    const wrongOrder = parseSplitPlanDraft(JSON.stringify({
      cycles: [{
        cycle_key: "C1", materials: [{ ref: "n" }],
        slice_order: ["verify", "impl"], entry_logical_step_id: "verify",
      }],
    }), { logicalSteps: APPROVED });
    expect(wrongOrder.errors.some((e) => e.includes("依赖顺序") || e.includes("首片"))).toBe(true);

    const wrongDeps = parseSplitPlanDraft(JSON.stringify({
      cycles: [{
        cycle_key: "C1", materials: [{ ref: "n" }], slice_order: ["impl", "verify"],
        logical_steps: [
          { logical_step_id: "impl", depends_on: [] },
          { logical_step_id: "verify", depends_on: ["ghost"] },
        ],
      }],
    }), { logicalSteps: APPROVED });
    expect(wrongDeps.errors.some((e) => e.includes("depends_on"))).toBe(true);
  });

  it("rejects an entry that is not the first slice", () => {
    const result = parseSplitPlanDraft(JSON.stringify({
      cycles: [{
        cycle_key: "C1", materials: [{ ref: "n" }],
        slice_order: ["impl", "verify"], entry_logical_step_id: "verify",
      }],
    }), { logicalSteps: APPROVED });
    expect(result.errors.some((e) => e.includes("entry_logical_step_id") && e.includes("首片"))).toBe(true);
  });

  it("validates role_overrides against approved steps and verifier separation", () => {
    const unknown = parseSplitPlanDraft(JSON.stringify({
      cycles: [{
        cycle_key: "C1", materials: [{ ref: "n" }], slice_order: ["impl", "verify"],
        role_overrides: { ghost: "tester" },
      }],
    }), { logicalSteps: APPROVED });
    expect(unknown.errors.some((e) => e.includes("role_overrides") && e.includes("ghost"))).toBe(true);

    const verifier = parseSplitPlanDraft(JSON.stringify({
      cycles: [{
        cycle_key: "C1", materials: [{ ref: "n" }], slice_order: ["impl", "verify"],
        role_overrides: { verify: "auditor" },
      }],
    }), { logicalSteps: APPROVED });
    expect(verifier.errors.some((e) => e.includes("verifier"))).toBe(true);
  });

  it("enforces configured slice ceilings", () => {
    const result = parseSplitPlanDraft(JSON.stringify(PLAN), {
      logicalSteps: APPROVED,
      maxCycles: 1,
      maxSlices: 1,
    });
    expect(result.errors.some((e) => e.includes("上限 1"))).toBe(true);
  });

  it("exposes logical steps in the plan view and surfaces coverage errors", () => {
    const row = plannedRow({
      plan_json: JSON.stringify({
        cycles: [{ cycle_key: "C1", materials: [{ ref: "n" }], slice_order: ["impl"] }],
      }),
    });
    const view = splitPlanView(row, undefined, { logicalSteps: APPROVED });
    expect(view.logicalSteps).toEqual(APPROVED);
    expect(view.phase).toBe("error");
    expect(view.errors.some((e) => e.includes("verify"))).toBe(true);
  });
});

describe("approvedLogicalStepsFromContext", () => {
  it("reads the approved Loop Body from the split-plan context read model", async () => {
    const { approvedLogicalStepsFromContext } = await import("./splitPlan");
    const steps = approvedLogicalStepsFromContext({
      loops: [
        {
          loop_item_id: "loop_1",
          step_id: "S2",
          legacy_cycle_source: false,
          logical_steps: [
            { logical_step_id: "impl", title: "实现", depends_on: [], role_slug: "developer" },
            { logical_step_id: "verify", depends_on: ["impl"], verifier_role: "auditor" },
          ],
        },
        {
          loop_item_id: "loop_legacy",
          legacy_cycle_source: true,
          logical_steps: [{ logical_step_id: "old" }],
        },
      ],
    }, "loop_1");
    expect(steps.map((step) => step.id)).toEqual(["impl", "verify"]);
    expect(steps[1].dependsOn).toEqual(["impl"]);
    expect(steps[0].roleSlug).toBe("developer");
    expect(steps[1].verifierRole).toBe("auditor");
  });
});
