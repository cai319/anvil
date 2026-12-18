import { describe, expect, it } from "vitest";
import { parseHitlMetrics } from "./governance";

describe("parseHitlMetrics", () => {
  it("narrows the generated open payload into structured dashboard counts", () => {
    const parsed = parseHitlMetrics({
      metrics: {
        open: {
          total: 3,
          blocking: 1,
          by_kind: { l1_gate: 2, l2_request: 1 },
        },
        duplicate: { rate: 0.1, extra_open: 1 },
        transfer: { rate: 0.2, l3_ops: 1, human_actions: 5 },
        autonomy: { rate: 0.5, resolved: 4, autonomous: 2 },
        orphan: { rate: 0, open: 0 },
        noise: { rate: 0, l4_open_notices: 0, l4_in_main: 0 },
        sla: { rate: 0.25, due: 4, overdue: 1, overdue_by_kind: { l1_gate: 1 } },
      },
      noise: {
        total: 2,
        by_producer: [{ producer: "system", count: 2, open: 1, resolved: 1 }],
      },
      l3_ops: [{
        id: "op-1",
        object_type: "task",
        object_id: "T1",
        action: "approve",
        title: "批准任务",
        task_id: "T1",
        created_at: "2026-01-01T00:00:00Z",
      }],
    });
    expect(parsed.metrics.open).toEqual({
      total: 3,
      blocking: 1,
      by_kind: { l1_gate: 2, l2_request: 1 },
    });
    expect(parsed.metrics.sla.overdue).toBe(1);
    expect(parsed.noise.by_producer[0]).toEqual({
      producer: "system", count: 2, open: 1, resolved: 1,
    });
    expect(parsed.l3_ops[0]).toMatchObject({ id: "op-1", action: "approve" });
  });

  it("defaults missing/malformed sections instead of throwing", () => {
    const parsed = parseHitlMetrics(
      JSON.parse(JSON.stringify({ metrics: {}, noise: { by_producer: "bad" }, l3_ops: [null, "x"] })),
    );
    expect(parsed.metrics.open).toEqual({ total: 0, blocking: 0, by_kind: {} });
    expect(parsed.metrics.sla).toEqual({ rate: 0, due: 0, overdue: 0, overdue_by_kind: {} });
    expect(parsed.noise).toEqual({ total: 0, by_producer: [] });
    expect(parsed.l3_ops).toEqual([]);
  });
});
