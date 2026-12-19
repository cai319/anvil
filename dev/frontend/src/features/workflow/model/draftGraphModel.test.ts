import { describe, expect, it } from "vitest";
import type { DraftStepView } from "../../templates/model/draftView";
import { layoutDraftGraph } from "./draftGraphModel";

function step(id: string, dependsOn: string[] = []): DraftStepView {
  return {
    id, title: id, assignment: "角色 dev", kind: "task",
    dependsOn, entry: [], acceptance: [], loop: null,
  };
}

describe("layoutDraftGraph", () => {
  it("lays out dependencies left-to-right and parallel siblings in one column", () => {
    const layout = layoutDraftGraph([
      step("S1"),
      step("S2", ["S1"]),
      step("S3", ["S1"]),
      step("S4", ["S2", "S3"]),
    ]);
    const positions = Object.fromEntries(layout.nodes.map((node) => [node.step.id, node]));
    expect(positions.S1.x).toBeLessThan(positions.S2.x);
    expect(positions.S2.x).toBe(positions.S3.x);
    expect(positions.S2.y).not.toBe(positions.S3.y);
    expect(positions.S4.x).toBeGreaterThan(positions.S2.x);
    expect(layout.edges.map((edge) => `${edge.from}->${edge.to}`).sort()).toEqual([
      "S1->S2", "S1->S3", "S2->S4", "S3->S4",
    ]);
  });

  it("ignores missing dependencies and survives cycles", () => {
    const layout = layoutDraftGraph([
      step("A", ["missing", "B"]),
      step("B", ["A"]),
    ]);
    expect(layout.nodes).toHaveLength(2);
    expect(layout.edges.some((edge) => edge.from === "missing")).toBe(false);
    expect(layout.width).toBeGreaterThan(0);
    expect(layout.height).toBeGreaterThan(0);
  });
});
