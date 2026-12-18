/**
 * 决策打回回边的几何布局（纯函数）。
 *
 * 单个决策步骤可能有多个打回目标（例如 T5 → T3、T4）。如果每条回边都从
 * 源节点顶部中点起弧、按同样的落点抬升，两条虚线会在顶部几乎完全重合，
 * 看起来像一条“重影”边。这里按水平跨度排序并错开起点与抬升高度，保证
 * 多条打回边在图上可区分。
 */
export interface ReworkEdgeGeometry {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  lift: number;
}

export interface ReworkNodePoint {
  x: number;
  y: number;
}

export function layoutReworkEdges(
  source: ReworkNodePoint,
  targets: ReworkNodePoint[],
  nodeWidth: number,
): ReworkEdgeGeometry[] {
  const count = targets.length;
  if (count === 0) return [];
  const ordered = targets
    .map((target) => ({
      target,
      span: Math.abs(target.x - source.x),
    }))
    .sort((a, b) => b.span - a.span);
  return ordered.map(({ target, span }, index) => {
    // 多目标时在源/目标节点顶部错开锚点，避免所有箭头落在同一点。
    const spread = count > 1 ? (index - (count - 1) / 2) * 12 : 0;
    const x1 = source.x + nodeWidth / 2 + spread;
    const y1 = source.y;
    const x2 = target.x + nodeWidth / 2 + spread;
    const y2 = target.y;
    // 长弧抬得更高；多条边按排序逐条降低，避免顶部水平段重合。
    const lift = Math.max(24, Math.min(72, 30 + span * 0.12) - index * 14);
    return { x1, y1, x2, y2, lift };
  });
}
