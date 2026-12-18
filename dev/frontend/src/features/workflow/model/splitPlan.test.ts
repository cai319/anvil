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
