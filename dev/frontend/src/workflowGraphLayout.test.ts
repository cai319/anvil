import { describe, expect, it } from "vitest";
import { layoutReworkEdges } from "./workflowGraphLayout";

describe("layoutReworkEdges", () => {
  it("keeps single-target rework edges centered on the node", () => {
    const [edge] = layoutReworkEdges(
      { x: 1200, y: 88 },
      [{ x: 800, y: 88 }],
      240,
    );
    expect(edge.x1).toBe(1320);
    expect(edge.x2).toBe(920);
    expect(edge.lift).toBeGreaterThanOrEqual(24);
    expect(edge.lift).toBeLessThanOrEqual(72);
  });

  it("staggering multiple reject targets prevents a ghosted double arc", () => {
    // T5 rejects back to both T3 and T4 in task a050ec90.
    const edges = layoutReworkEdges(
      { x: 1248, y: 88 },
      [{ x: 760, y: 88 }, { x: 1064, y: 88 }],
      240,
    );
    expect(edges).toHaveLength(2);
    expect(Math.abs(edges[0].lift - edges[1].lift)).toBeGreaterThanOrEqual(12);
    expect(edges[0].x1).not.toBe(edges[1].x1);
    expect(new Set(edges.map((edge) => edge.x2)).size).toBe(2);
    for (const edge of edges) {
      expect(edge.lift).toBeGreaterThanOrEqual(24);
      expect(edge.lift).toBeLessThanOrEqual(72);
    }
  });

  it("returns no edges without targets", () => {
    expect(layoutReworkEdges({ x: 0, y: 0 }, [], 240)).toEqual([]);
  });
});
