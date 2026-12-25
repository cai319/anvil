import { Icon } from "../../../shared/ui/Icon";

/** Static planning hint. Runtime activity has its own independently updated badge. */
export function SubagentHint({ count }: { count?: number }) {
  const title = count == null
    ? "规划允许使用只读子代理，实际启动取决于运行时。子代理不独立验收。"
    : `其中 ${count} 个切片在规划中允许使用只读子代理。图标不代表正在运行。`;
  return (
    <span className="wf-subagent-mark" role="img" aria-label={title} title={title}>
      <Icon name="network" size={14} />
    </span>
  );
}
