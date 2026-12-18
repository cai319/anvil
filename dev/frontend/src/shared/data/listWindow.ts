/**
 * 长列表窗口化：只把前 N 条（或最近 N 条）放进 DOM，其余用计数代替。
 *
 * 纯函数，便于在 node 环境的 vitest 里直接覆盖；组件只负责持有 limit 状态。
 * 这不是滚动虚拟化，但能保证大列表不会一次性渲染全部节点。
 */
export const DEFAULT_LIST_LIMIT = 100;
export const DEFAULT_LIST_STEP = 100;

export interface WindowSlice<T> {
  visible: readonly T[];
  /** 未渲染的条目数量。head 窗口是尾部，tail 窗口是头部。 */
  hidden: number;
}

function normalizedLimit(limit: number): number {
  if (!Number.isFinite(limit)) return 0;
  return Math.max(0, Math.floor(limit));
}

/** 浏览型列表：保留开头 N 条。 */
export function headWindow<T>(items: readonly T[], limit: number): WindowSlice<T> {
  const n = normalizedLimit(limit);
  if (items.length <= n) return { visible: items, hidden: 0 };
  return { visible: items.slice(0, n), hidden: items.length - n };
}

/** 流式/回放列表：保留最近 N 条，较早的计入 hidden。 */
export function tailWindow<T>(items: readonly T[], limit: number): WindowSlice<T> {
  const n = normalizedLimit(limit);
  if (items.length <= n) return { visible: items, hidden: 0 };
  return { visible: items.slice(items.length - n), hidden: items.length - n };
}

/** “显示更多”按钮：至少前进 1，最多到 total。 */
export function growWindowLimit(limit: number, total: number, step: number): number {
  const current = normalizedLimit(limit);
  const cap = normalizedLimit(total);
  const advance = Math.max(1, normalizedLimit(step));
  return Math.min(cap, current + advance);
}
