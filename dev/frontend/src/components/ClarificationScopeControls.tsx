import { coverageWarningLabel } from "../clarifyLedger";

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
