import {
  coverageNotice,
  coverageWarningLabel,
  type ClarificationCoverage,
} from "../clarifyLedger";

/**
 * #462：澄清覆盖度提示（strict 过程缺口 / 历史未分类）。
 *
 * 只提示、不阻塞确认；可度量时才列出「尚未就结构化问题确认」的维度。
 * 历史问题缺维度时只说明无法计算覆盖度，不输出具体维度的否定结论。
 */
export function CoverageWarningNotice({
  coverage,
  warnings = [],
}: {
  coverage?: ClarificationCoverage | null;
  warnings?: string[];
}) {
  const notice = coverageNotice(coverage, warnings);
  if (notice.kind === "none") return null;
  if (notice.kind === "unmeasurable") {
    return (
      <div
        className="muted ibc-ledger-coverage ibc-coverage-warning"
        role="status"
        aria-label="覆盖度不可度量"
      >
        <span>{notice.message}</span>
      </div>
    );
  }
  return (
    <div
      className="muted ibc-ledger-coverage ibc-coverage-warning"
      role="status"
      aria-label="澄清覆盖缺口"
    >
      <span>澄清记录（过程缺口，不阻塞确认）：</span>
      {notice.dimensions.map((dimension) => (
        <span key={dimension} className="ibc-ledger-coverage-warning">
          尚未就结构化问题确认：{coverageWarningLabel(dimension)}
        </span>
      ))}
    </div>
  );
}
