/**
 * 列表页加载三态：加载中 / 错误 / 空态 / 就绪。
 *
 * 关键约束：首次成功加载完成前绝不推断“空”。`loaded` 只在一次成功响应后置真，
 * 因此慢请求不会把“暂无数据”错误地展示给用户。
 */
export type LoadPhase = "loading" | "error" | "empty" | "ready";

export interface LoadPhaseInput {
  /** 是否至少成功加载过一次。 */
  loaded: boolean;
  /** 最近一次加载的错误消息（成功后会清空）。 */
  error: string | null;
  /** 当前已有条目数。 */
  count: number;
}

export function loadPhase({ loaded, error, count }: LoadPhaseInput): LoadPhase {
  if (!loaded) return error ? "error" : "loading";
  return count === 0 ? "empty" : "ready";
}
