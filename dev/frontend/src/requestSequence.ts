/**
 * 请求序号守卫：慢响应只允许最新一次请求改写 UI。
 *
 * 典型场景是快速切换频道：A 的响应晚于 B 到达时，必须被丢弃而不是覆盖 B。
 * 纯对象、无 React 依赖，可直接用 Vitest 覆盖。
 */
export interface LatestRequestGate {
  /** 标记一次新请求开始，返回其序号。 */
  begin(): number;
  /** 该序号是否仍是当前（最新）请求。 */
  isCurrent(token: number): boolean;
  /** 让所有在途请求失效（例如切换选择、卸载时）。 */
  invalidate(): void;
}

export function createLatestRequestGate(): LatestRequestGate {
  let current = 0;
  return {
    begin: () => ++current,
    isCurrent: (token) => token === current,
    invalidate: () => { current += 1; },
  };
}
