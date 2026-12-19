import type {
  DecisionRecord, ReviewPacket,
} from "../../../workflow/api/workflows";
import { EvidenceCoverageMatrixSection } from "../../../workflow/components/EvidenceCoverageMatrixSection";
import { formatDateTime } from "../../../../shared/ui/time";
import {
  GATE_MANUAL_VERDICT_OPTIONS,
  type GateManualVerdict,
} from "./gateReviewPresentation";

const EVIDENCE_KIND_LABEL: Record<string, string> = {
  file: "文件",
  test: "测试",
  command: "命令",
  artifact: "产物",
  url: "链接",
  note: "说明",
  summary: "摘要",
};

const VERDICT_LABEL: Record<string, string> = {
  met: "通过",
  unmet: "未通过",
  "n.a.": "不适用",
  unknown: "未判定",
};

const VERDICT_MARK: Record<string, string> = {
  met: "✓",
  unmet: "✗",
  "n.a.": "—",
  unknown: "?",
};

type ArtifactBundle = NonNullable<ReviewPacket["artifact"]>;
type PlanReview = NonNullable<ReviewPacket["plan_review"]>;

export function GateArtifactSection({ bundle }: { bundle: ArtifactBundle }) {
  const artifactSpec = bundle.spec ?? null;
  const artifactVerification = bundle.verification ?? null;
  if (!artifactSpec) return null;
  return (
    <section className="gate-section">
      <h4>
        产物落盘（共享分支 canonical）
        <span className={`badge ${artifactVerification?.ok ? "badge-done" : "gate-stale"}`}>
          {artifactVerification?.ok ? "指纹匹配" : "未匹配"}
        </span>
      </h4>
      <div className="gate-upstream">
        <span className="muted">分支</span>
        <span className="mono">{artifactSpec.branch}</span>
        <span className="muted">commit</span>
        <span className="mono">
          {artifactVerification?.commit || artifactSpec.commit || "—"}
        </span>
        {artifactVerification?.expected_commit && (
          <>
            <span className="muted">期望 commit</span>
            <span className="mono">{artifactVerification.expected_commit}</span>
          </>
        )}
      </div>
      {artifactSpec.files.length > 0 && (
        <table className="gate-plan-table">
          <thead>
            <tr>
              <th>required file</th>
              <th>期望 sha256</th>
              <th>实际 sha256</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {artifactSpec.files.map((file) => {
              const checked = artifactVerification?.files?.find(
                (entry) => entry.path === file.path);
              return (
                <tr key={file.path}>
                  <td className="mono">{file.path}</td>
                  <td className="mono muted" title={file.sha256}>
                    {file.sha256.slice(0, 12)}…
                  </td>
                  <td className="mono muted"
                    title={checked?.actual_sha256 ?? ""}>
                    {checked?.actual_sha256
                      ? `${checked.actual_sha256.slice(0, 12)}…`
                      : "缺失"}
                  </td>
                  <td>
                    {checked?.ok
                      ? <span className="badge badge-done">匹配</span>
                      : <span className="badge gate-stale">不匹配</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {(artifactVerification?.errors?.length ?? 0) > 0 && (
        <div className="gate-tags">
          {artifactVerification!.errors.map((err) => (
            <span key={err} className="badge gate-risk">{err}</span>
          ))}
        </div>
      )}
    </section>
  );
}

export function GateEvidenceSection({
  evidence, evidenceRequired,
}: {
  evidence: ReviewPacket["evidence"];
  evidenceRequired?: boolean;
}) {
  return (
    <section className="gate-section">
      <h4>证据 <span className="muted">{evidence.length}</span></h4>
      {evidence.length === 0 && (
        <p className="muted">未提交可核验证据。{evidenceRequired ? "本步骤要求证据。" : ""}</p>
      )}
      <div className="gate-evidence-list">
        {evidence.map((e) => (
          <div key={e.id} className={`gate-evidence ${e.fresh ? "" : "is-stale"}`}>
            <span className="gate-evidence-kind">{EVIDENCE_KIND_LABEL[e.kind] || e.kind}</span>
            <div className="gate-evidence-main">
              <span className="gate-evidence-ref mono" title={e.ref}>{e.ref}</span>
              {e.label && e.label !== e.ref && <span className="muted">{e.label}</span>}
            </div>
            <span className={`badge ${e.fresh ? "badge-done" : "gate-stale"}`}>
              {e.fresh ? "fresh" : "stale"}
            </span>
            {e.captured_at && (
              <span className="muted gate-evidence-time">{formatDateTime(e.captured_at)}</span>
            )}
            {e.digest && (
              <span className="muted mono gate-evidence-digest" title={e.digest}>
                {e.digest.slice(0, 12)}…
              </span>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}

export function GateAcceptanceSection({
  acceptance, isDecision, manualVerdicts, onVerdictChange,
}: {
  acceptance: ReviewPacket["acceptance"];
  isDecision: boolean;
  manualVerdicts: Record<string, GateManualVerdict | undefined>;
  onVerdictChange: (id: string, patch: Partial<GateManualVerdict>) => void;
}) {
  return (
    <section className="gate-section">
      <h4>逐项验收判定</h4>
      {acceptance.length === 0 && <p className="muted">未定义验收标准。</p>}
      <ul className="gate-acceptance">
        {acceptance.map((a, i) => (
          <li key={`${a.id ?? a.criterion}-${i}`}>
            <span className={`gate-check is-${a.status}`}>
              {VERDICT_MARK[a.status] ?? "?"}
            </span>
            <span>{a.criterion}</span>
            <span className="muted">
              {VERDICT_LABEL[a.status] ?? a.status}
              {a.source ? ` · ${a.source === "manual" ? "manual" : "engine"}` : ""}
            </span>
            {a.evidence_refs.length > 0 && (
              <span className="muted">证据 {a.evidence_refs.join("、")}</span>
            )}
            {isDecision && a.source === "manual" && a.id && (
              <span className="gate-manual-verdict">
                <select
                  value={manualVerdicts[a.id]?.status ?? ""}
                  onChange={(e) => onVerdictChange(a.id!, { status: e.target.value })}>
                  <option value="">请选择</option>
                  {GATE_MANUAL_VERDICT_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
                <input
                  placeholder="证据引用（逗号分隔）"
                  value={manualVerdicts[a.id]?.evidence_refs ?? ""}
                  onChange={(e) => onVerdictChange(a.id!, { evidence_refs: e.target.value })} />
              </span>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function GatePlanReviewSection({ planReview }: { planReview: PlanReview }) {
  return (
    <>
      <section className="gate-section">
        <h4>切片表 <span className="muted">{planReview.slices.length}</span></h4>
        <table className="gate-plan-table">
          <thead>
            <tr>
              <th>切片</th><th>范围</th><th>验收</th><th>标记</th>
            </tr>
          </thead>
          <tbody>
            {planReview.slices.map((slice) => (
              <tr key={slice.id}>
                <td>
                  <span className="mono">{slice.id}</span>
                  <span>{slice.title}</span>
                </td>
                <td className="muted">
                  {slice.scope_paths.length > 0
                    ? slice.scope_paths.join("、") : "—"}
                </td>
                <td className="muted">{slice.acceptance.join("、") || "—"}</td>
                <td>
                  {slice.enabling && (
                    <span className="badge gate-risk">enabling</span>
                  )}
                  {slice.enabling && (
                    <span className="muted"> → {slice.enables.join("、")}</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="gate-section">
        <h4>Brief 覆盖矩阵 <span className="muted">{planReview.coverage.length}</span></h4>
        {planReview.coverage.length === 0 && (
          <p className="muted">未确认 Brief 或没有验收条目。</p>
        )}
        <ul className="gate-plan-coverage">
          {planReview.coverage.map((row) => (
            <li key={`${row.index}-${row.acceptance}`}>
              <span className={`gate-plan-status is-${row.status}`}>
                {row.status === "covered" ? "覆盖" : row.status === "deferred" ? "延期" : "未覆盖"}
              </span>
              <span>{row.acceptance}</span>
              <span className="muted">
                {row.status === "covered"
                  ? row.source === "workflow"
                    ? "工作流阶段出口准则"
                    : row.slices.length
                      ? `切片 ${row.slices.join("、")}`
                      : "已覆盖"
                  : row.status === "deferred"
                    ? `理由：${row.deferred_reason || "未填写"}`
                    : "无切片覆盖"}
              </span>
            </li>
          ))}
        </ul>
        {planReview.non_goal_conflicts.length > 0 && (
          <div className="gate-plan-blocking">
            非目标冲突：
            {planReview.non_goal_conflicts.map((conflict) => (
              <div key={`${conflict.non_goal}-${conflict.slice_id}`}>
                {conflict.non_goal} ↔ {conflict.slice_id}（
                {conflict.scope_paths.join("、")}）
              </div>
            ))}
          </div>
        )}
        {planReview.blocking.length > 0 && (
          <div className="gate-tags">
            {planReview.blocking.map((item) => (
              <span key={item} className="badge gate-risk">{item}</span>
            ))}
          </div>
        )}
      </section>

      <EvidenceCoverageMatrixSection
        matrix={planReview.evidence_coverage_matrix}
        showBlocking={false}
      />

      <section className="gate-section">
        <h4>manual 预估与 enabling</h4>
        <p className="muted">
          manual {planReview.manual_estimate.manual}/
          {planReview.manual_estimate.total}
          （{(planReview.manual_estimate.ratio * 100).toFixed(0)}%，阈值 {(planReview.manual_estimate.threshold * 100).toFixed(0)}%）
          {planReview.manual_estimate.exceeds_threshold ? " · 超过阈值" : ""}
        </p>
        {planReview.enabling.length === 0 ? (
          <p className="muted">没有 enabling 切片。</p>
        ) : (
          <div className="gate-tags">
            {planReview.enabling.map((entry) => (
              <span key={entry.slice_id} className="badge">
                {entry.slice_id} → {entry.enables.join("、")} ·
                {entry.checks.join("/")}
              </span>
            ))}
          </div>
        )}
      </section>
    </>
  );
}

export function GateUpstreamSection({ upstream }: { upstream: ReviewPacket["upstream"] }) {
  if (upstream.length === 0) return null;
  return (
    <section className="gate-section">
      <h4>上游结论</h4>
      {upstream.map((u) => (
        <div key={u.step_id} className="gate-upstream">
          <span className="mono">{u.step_id}</span>
          <strong>{u.title || u.step_id}</strong>
          <span className="muted">{u.decision}</span>
          {u.summary && <p className="muted">{u.summary}</p>}
        </div>
      ))}
    </section>
  );
}

export function GateRisksSection({ risks }: { risks: ReviewPacket["risks"] }) {
  if (risks.length === 0) return null;
  return (
    <section className="gate-section">
      <h4>风险与升级触发</h4>
      <div className="gate-tags">
        {risks.map((r) => <span key={r} className="badge gate-risk">{r}</span>)}
      </div>
    </section>
  );
}

export function GateDecisionHistorySection({
  decisions, decisionLabel,
}: {
  decisions: readonly DecisionRecord[];
  decisionLabel: (decision?: string | null) => string;
}) {
  return (
    <section className="gate-section">
      <h4>决策记录 <span className="muted">{decisions.length}</span></h4>
      {decisions.length === 0 && <p className="muted">暂无历史决策。</p>}
      <div className="gate-decision-list">
        {decisions.map((d) => (
          <div key={d.id} className="gate-decision">
            <span className={`badge ${d.decision === "reject" ? "badge-in_review" : "badge-done"}`}>
              {decisionLabel(d.decision)}
            </span>
            <span className="muted">{d.decider_type === "human" ? "自然人" : d.decider}</span>
            <span className="muted">{formatDateTime(d.created_at)}</span>
            {d.feedback && <span className="gate-decision-feedback">{d.feedback}</span>}
            {d.rework_targets.length > 0 && (
              <span className="muted">返工：{d.rework_targets.join("、")}</span>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
