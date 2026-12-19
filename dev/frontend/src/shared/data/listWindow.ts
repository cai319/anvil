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

/** 滚动虚拟化的默认上下预渲染行数。 */
export const DEFAULT_VIRTUAL_OVERSCAN = 4;

export interface VirtualWindowInput {
  total: number;
  scrollTop: number;
  viewportHeight: number;
  /** Estimated fixed row height used to locate the viewport; rows keep natural height. */
  itemHeight: number;
  overscan?: number;
}

export interface VirtualWindow {
  /** First rendered index (inclusive). */
  start: number;
  /** Last rendered index (exclusive). */
  end: number;
  /** Spacer height before the first rendered row. */
  offsetTop: number;
  /** Spacer height after the last rendered row. */
  offsetBottom: number;
  totalHeight: number;
  hiddenBefore: number;
  hiddenAfter: number;
}

function finiteNonNegative(value: number, fallback: number): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.max(0, value);
}

/**
 * 计算滚动虚拟窗口：只渲染视口附近的行，其余用上下 spacer 占位。
 *
 * 纯函数，便于在 node 环境的 vitest 中覆盖；组件按 estimate 行高定位，
 * 实际行高可变（聊天/回放事件高度不同）时仍保留自然高度。
 */
export function virtualWindow(input: VirtualWindowInput): VirtualWindow {
  const total = normalizedLimit(input.total);
  const itemHeight = input.itemHeight > 0 && Number.isFinite(input.itemHeight)
    ? input.itemHeight
    : 1;
  const scrollTop = finiteNonNegative(input.scrollTop, 0);
  const viewportHeight = finiteNonNegative(input.viewportHeight, 0);
  const overscan = normalizedLimit(input.overscan ?? DEFAULT_VIRTUAL_OVERSCAN);
  const totalHeight = total * itemHeight;
  if (total === 0) {
    return {
      start: 0,
      end: 0,
      offsetTop: 0,
      offsetBottom: 0,
      totalHeight: 0,
      hiddenBefore: 0,
      hiddenAfter: 0,
    };
  }
  const firstVisible = Math.floor(scrollTop / itemHeight);
  const lastVisible = Math.ceil((scrollTop + viewportHeight) / itemHeight);
  const start = Math.max(0, Math.min(total, firstVisible - overscan));
  const end = Math.max(start, Math.min(total, lastVisible + overscan));
  return {
    start,
    end,
    offsetTop: start * itemHeight,
    offsetBottom: (total - end) * itemHeight,
    totalHeight,
    hiddenBefore: start,
    hiddenAfter: total - end,
  };
}
