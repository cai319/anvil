/**
 * Slice/cycle/loop 术语与纯展示格式化（issue #23 / #426 / #437）。
 *
 * 读模型解析、分组与状态聚合统一在 ``workflowViewModel.ts``；本模块只保留
 * UI 共用的术语常量与纯格式化 helper，不持有第二套公共读模型。
 */

export const LOOP_TERM = "循环";
export const CYCLE_TERM = "迭代";
export const SLICE_TERM = "块";

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/** cycle 分组标题：有标题时保留人类可读名称，否则用序号。 */
export function cycleGroupLabel(index: number, title?: string | null): string {
  const name = text(title);
  return name ? `${index + 1}. ${name}` : `${CYCLE_TERM} ${index + 1}`;
}

/** slice 块进度文案，例如 “2/3 块”。 */
export function sliceBlockLabel(
  cycle: { done_count: number; slice_count: number },
): string {
  return `${cycle.done_count}/${cycle.slice_count} ${SLICE_TERM}`;
}
