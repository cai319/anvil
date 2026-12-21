import { expect, it } from "vitest";
import { templateViewport } from "./workflowView";

it("fits eight columns on a wide canvas and keeps the first step visible on smaller screens", () => {
  const nodes = Array.from({ length: 8 }, (_, i) => ({ position: { x: 48 + 320 * i, y: 48 } }));
  for (const width of [280, 860, 1500, 2700]) {
    const { x, y, zoom } = templateViewport(nodes, width, 600);
    expect(zoom).toBeGreaterThanOrEqual(1);
    expect(x + 48 * zoom).toBeGreaterThanOrEqual(0);
    expect(x + (48 + 240) * zoom).toBeLessThanOrEqual(width);
    expect(y + 48 * zoom).toBeGreaterThanOrEqual(0);
    if (width >= 2700) expect(x + (48 + 320 * 7 + 240) * zoom).toBeLessThanOrEqual(width);
  }
});
