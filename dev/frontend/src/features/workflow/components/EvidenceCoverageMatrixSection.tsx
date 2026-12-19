import type { EvidenceCoverageMatrix } from "../../../shared/domain/evidenceCoverage";

function kindText(row: EvidenceCoverageMatrix["rows"][number]): string {
  if (row.requirement_kinds && row.requirement_kinds.length > 1) {
    return row.requirement_kinds.join("/");
  }
  return row.requirement_kind || row.requirement_kinds?.[0] || "—";
}

function candidateText(row: EvidenceCoverageMatrix["rows"][number]): string {
  const source = row.candidate_source;
  if (!source) return "—";
  const kinds = source.allowed_kinds?.length ? ` (${source.allowed_kinds.join("/")})` : "";
  const preferred = source.preferred_kind ? ` → ${source.preferred_kind}` : "";
  return `${source.source || "—"}${kinds}${preferred}`;
}

export function EvidenceCoverageMatrixSection({
  matrix, showBlocking = true,
}: {
  matrix?: EvidenceCoverageMatrix | null;
  showBlocking?: boolean;
}) {
  if (!matrix) return null;
  const rows = matrix.rows || [];
  const uncovered = matrix.uncovered_acceptance || [];
  const blocking = matrix.blocking || [];
  if (rows.length === 0 && uncovered.length === 0 && blocking.length === 0) {
    return null;
  }
  return (
    <section className="gate-section" data-testid="evidence-coverage-matrix">
      <h4>
        Evidence 覆盖矩阵 <span className="muted">{rows.length}</span>
        {matrix.ok === false && <span className="badge gate-risk">blocking</span>}
      </h4>
      {rows.length === 0 ? (
        <p className="muted">没有声明的证据 requirement。</p>
      ) : (
        <table className="gate-plan-table">
          <thead>
            <tr>
              <th>验收</th>
              <th>生产 Slice</th>
              <th>证据 requirement</th>
              <th>候选来源</th>
              <th>Verify Slice / 方法</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={`${row.producer_slice}-${row.requirement_id}-${row.acceptance_ref || index}`}>
                <td>{row.acceptance || row.acceptance_ref || "—"}</td>
                <td>
                  <span className="mono">{row.producer_slice}</span>
                  {row.producer_title && (
                    <span className="muted"> {row.producer_title}</span>
                  )}
                </td>
                <td>
                  <span className="mono">{row.requirement_id}</span>
                  <span className="muted"> [{kindText(row)}] </span>
                  <span>{row.requirement_description || "—"}</span>
                  {row.deliverables.length > 0 && (
                    <div className="muted">
                      交付件：{row.deliverables.join("、")}
                    </div>
                  )}
                </td>
                <td className="mono">{candidateText(row)}</td>
                <td>
                  {row.verify_slices.length > 0 ? (
                    <>
                      <span className="mono">{row.verify_slices.join("、")}</span>
                      {row.verification_methods.length > 0 && (
                        <div className="muted">
                          {row.verification_methods.join("；")}
                        </div>
                      )}
                    </>
                  ) : (
                    <span className="badge gate-risk">未被 verify 消费</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {uncovered.length > 0 && (
        <div className="gate-plan-blocking">
          未覆盖的 verify 验收：
          {uncovered.map((item) => (
            <div key={`${item.verify_slice}-${item.acceptance}`}>
              {item.verify_slice}：{item.acceptance}
            </div>
          ))}
        </div>
      )}
      {showBlocking && blocking.length > 0 && (
        <div className="gate-tags">
          {blocking.map((item) => (
            <span key={item} className="badge gate-risk">{item}</span>
          ))}
        </div>
      )}
    </section>
  );
}
