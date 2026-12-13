import { coverageWarningLabel } from "../clarifyLedger";

/**
 * #351：假设/风险在澄清期间变化时的显式范围影响确认。
 *
 * 问答记录本身不再在简报卡展示（会话里已经可见）；这里只保留会阻止确认的
 * 可操作项。未勾选时确认按钮禁用，不替代开放问题/阻塞问题门。
 */
export function ScopeImpactAck({
  required, checked, disabled, onChange,
}: {
  required: boolean;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  if (!required) return null;
  return (
    <label className="checkline ibc-ack ibc-scope-ack">
      <input type="checkbox" checked={checked} disabled={disabled}
        onChange={(e) => onChange(e.target.checked)} />
      我已查看并接受假设/风险变化对范围的影响
    </label>
  );
}

/**
 * #352：strict 任务的未覆盖维度提示。
 *
 * 只提示、不阻塞确认；非 strict 任务的 warnings 为空，不渲染。问答记录不在
 * 简报卡重复展示，因此这个警告是确认前唯一需要看到的覆盖信息。
 */
export function CoverageWarningNotice({ warnings }: { warnings: string[] }) {
  if (warnings.length === 0) return null;
  return (
    <div
      className="muted ibc-ledger-coverage ibc-coverage-warning"
      role="status"
      aria-label="未覆盖维度"
    >
      <span>以下方面未被已回答的问题覆盖（不阻塞确认）：</span>
      {warnings.map((dimension) => (
        <span key={dimension} className="ibc-ledger-coverage-warning">
          未覆盖：{coverageWarningLabel(dimension)}
        </span>
      ))}
    </div>
  );
}
